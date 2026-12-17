package search

import (
	"context"
	"errors"
	"net/http"
	"net/http/httptest"
	"strconv"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/query"
)

type fakeSearcher struct {
	results  []Result
	err      error
	calls    int
	tenantID uuid.UUID
	params   query.Params
}

func (f *fakeSearcher) Search(_ context.Context, tenantID uuid.UUID, params query.Params) ([]Result, error) {
	f.calls++
	f.tenantID = tenantID
	f.params = params
	return f.results, f.err
}

var testTenantID = uuid.MustParse("11111111-1111-1111-1111-111111111111")

func newSearchRequest(tenantID uuid.UUID, body string) *http.Request {
	request := httptest.NewRequest(http.MethodPost, "/search", strings.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	if tenantID != uuid.Nil {
		request = request.WithContext(auth.WithTenantID(request.Context(), tenantID))
	}
	return request
}

func serveSearch(searcher Searcher, request *http.Request) *httptest.ResponseRecorder {
	response := httptest.NewRecorder()
	NewHandler(searcher).ServeHTTP(response, request)
	return response
}

func TestSearchReturnsResultsAndPassesArguments(t *testing.T) {
	result := Result{
		DocumentID: testTenantID,
		Filename:   "manual.pdf",
		ChunkIndex: 2,
		PageStart:  3,
		PageEnd:    4,
		Content:    "texto",
		Score:      0.82,
	}
	searcher := &fakeSearcher{results: []Result{result}}

	response := serveSearch(searcher, newSearchRequest(testTenantID, `{"query":"consulta"}`))

	require.Equal(t, http.StatusOK, response.Code)
	require.JSONEq(t, `{"results":[{"document_id":"`+testTenantID.String()+`","filename":"manual.pdf","chunk_index":2,"page_start":3,"page_end":4,"content":"texto","score":0.82}]}`, response.Body.String())
	require.Equal(t, 1, searcher.calls)
	require.Equal(t, testTenantID, searcher.tenantID)
	require.Equal(t, query.Params{
		Query: "consulta",
		Limit: 10,
		Mode:  query.ModeSemantic,
	}, searcher.params)
}

func TestSearchAcceptsAndDeduplicatesDocumentIDs(t *testing.T) {
	id1 := uuid.MustParse("22222222-2222-2222-2222-222222222222")
	id2 := uuid.MustParse("33333333-3333-3333-3333-333333333333")
	searcher := &fakeSearcher{}

	response := serveSearch(searcher, newSearchRequest(
		testTenantID,
		`{"query":"consulta","document_ids":["`+id1.String()+`","`+id2.String()+`","`+id1.String()+`"]}`,
	))

	require.Equal(t, http.StatusOK, response.Code)
	require.Equal(t, []uuid.UUID{id1, id2}, searcher.params.DocumentIDs)

	searcherNull := &fakeSearcher{}
	responseNull := serveSearch(searcherNull, newSearchRequest(testTenantID, `{"query":"consulta","document_ids":null}`))

	require.Equal(t, http.StatusOK, responseNull.Code)
	require.Nil(t, searcherNull.params.DocumentIDs)
}

func TestSearchAcceptsMetadataFilter(t *testing.T) {
	docID := uuid.MustParse("22222222-2222-2222-2222-222222222222")
	searcher := &fakeSearcher{}
	body := `{"query":"consulta","document_ids":["` + docID.String() + `"],"metadata_filter":{"department":"legal","year":2026,"active":true}}`
	response := serveSearch(searcher, newSearchRequest(testTenantID, body))

	require.Equal(t, http.StatusOK, response.Code)
	require.Equal(t, []uuid.UUID{docID}, searcher.params.DocumentIDs)
	require.Equal(t, map[string]any{
		"department": "legal",
		"year":       float64(2026),
		"active":     true,
	}, searcher.params.MetadataFilter)

	for _, nullBody := range []string{
		`{"query":"consulta"}`,
		`{"query":"consulta","metadata_filter":null}`,
	} {
		s := &fakeSearcher{}
		resp := serveSearch(s, newSearchRequest(testTenantID, nullBody))
		require.Equal(t, http.StatusOK, resp.Code)
		require.Nil(t, s.params.MetadataFilter)
	}
}

func TestSearchRejectsUnauthenticatedContext(t *testing.T) {
	searcher := &fakeSearcher{}
	response := serveSearch(searcher, newSearchRequest(uuid.Nil, `{"query":"consulta"}`))

	require.Equal(t, http.StatusUnauthorized, response.Code)
	require.JSONEq(t, `{"error":"unauthorized"}`, response.Body.String())
	require.Zero(t, searcher.calls)
}

func TestSearchAcceptsLimitRange(t *testing.T) {
	for _, limit := range []int{1, 50} {
		t.Run(strconv.Itoa(limit), func(t *testing.T) {
			searcher := &fakeSearcher{}
			response := serveSearch(searcher, newSearchRequest(testTenantID, `{"query":"consulta","limit":`+strconv.Itoa(limit)+`}`))

			require.Equal(t, http.StatusOK, response.Code)
			require.Equal(t, limit, searcher.params.Limit)
		})
	}
}

func TestSearchAcceptsMinScoreRange(t *testing.T) {
	zero := 0.0
	mid := 0.65
	one := 1.0
	tests := []struct {
		name string
		raw  string
		want *float64
	}{
		{name: "zero", raw: "0", want: &zero},
		{name: "mid", raw: "0.65", want: &mid},
		{name: "one", raw: "1", want: &one},
		{name: "null", raw: "null", want: nil},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			searcher := &fakeSearcher{}
			response := serveSearch(searcher, newSearchRequest(testTenantID, `{"query":"consulta","min_score":`+test.raw+`}`))

			require.Equal(t, http.StatusOK, response.Code)
			if test.want == nil {
				require.Nil(t, searcher.params.MinScore)
			} else {
				require.NotNil(t, searcher.params.MinScore)
				require.Equal(t, *test.want, *searcher.params.MinScore)
			}
		})
	}
}

func TestSearchAcceptsMode(t *testing.T) {
	tests := []struct {
		name string
		body string
		want string
	}{
		{name: "omitted", body: `{"query":"consulta"}`, want: query.ModeSemantic},
		{name: "null", body: `{"query":"consulta","mode":null}`, want: query.ModeSemantic},
		{name: "semantic", body: `{"query":"consulta","mode":"semantic"}`, want: query.ModeSemantic},
		{name: "hybrid", body: `{"query":"consulta","mode":"hybrid"}`, want: query.ModeHybrid},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			searcher := &fakeSearcher{}
			response := serveSearch(searcher, newSearchRequest(testTenantID, test.body))

			require.Equal(t, http.StatusOK, response.Code)
			require.Equal(t, 1, searcher.calls)
			require.Equal(t, test.want, searcher.params.Mode)
		})
	}
}

func TestSearchAcceptsRerank(t *testing.T) {
	tests := []struct {
		name string
		body string
		want bool
	}{
		{name: "omitted", body: `{"query":"consulta"}`, want: false},
		{name: "null", body: `{"query":"consulta","rerank":null}`, want: false},
		{name: "false", body: `{"query":"consulta","rerank":false}`, want: false},
		{name: "true", body: `{"query":"consulta","rerank":true}`, want: true},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			searcher := &fakeSearcher{}
			response := serveSearch(searcher, newSearchRequest(testTenantID, test.body))

			require.Equal(t, http.StatusOK, response.Code)
			require.Equal(t, 1, searcher.calls)
			require.Equal(t, test.want, searcher.params.Rerank)
		})
	}
}

func TestSearchRejectsInvalidRequests(t *testing.T) {
	over50Distinct := make([]string, 51)
	over50Identical := make([]string, 51)
	for i := range over50Distinct {
		over50Distinct[i] = `"` + uuid.New().String() + `"`
		over50Identical[i] = `"` + testTenantID.String() + `"`
	}
	tests := []struct {
		name string
		body string
	}{
		{name: "invalid json", body: `{"query":`},
		{name: "extra field", body: `{"query":"consulta","extra":true}`},
		{name: "multiple values", body: `{"query":"consulta"}{"query":"otra"}`},
		{name: "empty query", body: `{"query":"   "}`},
		{name: "zero limit", body: `{"query":"consulta","limit":0}`},
		{name: "negative limit", body: `{"query":"consulta","limit":-1}`},
		{name: "limit over maximum", body: `{"query":"consulta","limit":51}`},
		{name: "negative min_score", body: `{"query":"consulta","min_score":-0.01}`},
		{name: "min_score over 1", body: `{"query":"consulta","min_score":1.01}`},
		{name: "string min_score", body: `{"query":"consulta","min_score":"0.5"}`},
		{name: "empty mode", body: `{"query":"consulta","mode":""}`},
		{name: "uppercase mode", body: `{"query":"consulta","mode":"HYBRID"}`},
		{name: "padded mode", body: `{"query":"consulta","mode":" hybrid "}`},
		{name: "unknown mode", body: `{"query":"consulta","mode":"lexical"}`},
		{name: "numeric mode", body: `{"query":"consulta","mode":123}`},
		{name: "boolean mode", body: `{"query":"consulta","mode":true}`},
		{name: "string rerank", body: `{"query":"consulta","rerank":"true"}`},
		{name: "numeric rerank", body: `{"query":"consulta","rerank":1}`},
		{name: "stream field", body: `{"query":"consulta","stream":true}`},
		{name: "empty document_ids", body: `{"query":"consulta","document_ids":[]}`},
		{name: "invalid document_id uuid", body: `{"query":"consulta","document_ids":["not-a-uuid"]}`},
		{name: "blank document_id", body: `{"query":"consulta","document_ids":[" "]}`},
		{name: "over 50 distinct document_ids", body: `{"query":"consulta","document_ids":[` + strings.Join(over50Distinct, ",") + `]}`},
		{name: "over 50 identical document_ids", body: `{"query":"consulta","document_ids":[` + strings.Join(over50Identical, ",") + `]}`},
		{name: "empty metadata_filter", body: `{"query":"consulta","metadata_filter":{}}`},
		{name: "null value in metadata_filter", body: `{"query":"consulta","metadata_filter":{"department":null}}`},
		{name: "nested object in metadata_filter", body: `{"query":"consulta","metadata_filter":{"department":{"name":"legal"}}}`},
		{name: "array in metadata_filter", body: `{"query":"consulta","metadata_filter":{"tags":["legal"]}}`},
		{name: "non-object metadata_filter", body: `{"query":"consulta","metadata_filter":"legal"}`},
		{name: "body over 16 KiB", body: `{"query":"` + strings.Repeat("a", 17*1024) + `"}`},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			searcher := &fakeSearcher{}
			response := serveSearch(searcher, newSearchRequest(testTenantID, test.body))

			require.Equal(t, http.StatusBadRequest, response.Code)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
			require.Zero(t, searcher.calls)
		})
	}
}

func TestSearchReturnsEmptyResultsArray(t *testing.T) {
	searcher := &fakeSearcher{}

	response := serveSearch(searcher, newSearchRequest(testTenantID, `{"query":"consulta"}`))

	require.Equal(t, http.StatusOK, response.Code)
	require.JSONEq(t, `{"results":[]}`, response.Body.String())
}

func TestSearchMapsSearcherErrors(t *testing.T) {
	tests := []struct {
		name       string
		err        error
		wantStatus int
		wantError  string
	}{
		{name: "invalid query", err: ErrInvalidQuery, wantStatus: http.StatusBadRequest, wantError: "bad_request"},
		{name: "inactive tenant", err: ErrInactiveTenant, wantStatus: http.StatusNotFound, wantError: "tenant_inactive"},
		{name: "unavailable", err: errors.New("secret detail"), wantStatus: http.StatusServiceUnavailable, wantError: "service_unavailable"},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			response := serveSearch(&fakeSearcher{err: test.err}, newSearchRequest(testTenantID, `{"query":"consulta"}`))

			require.Equal(t, test.wantStatus, response.Code)
			require.JSONEq(t, `{"error":"`+test.wantError+`"}`, response.Body.String())
			require.NotContains(t, response.Body.String(), "secret detail")
		})
	}
}
