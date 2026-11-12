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
)

type fakeSearcher struct {
	results     []Result
	err         error
	calls       int
	tenantID    uuid.UUID
	query       string
	limit       int
	documentIDs []uuid.UUID
}

func (f *fakeSearcher) Search(_ context.Context, tenantID uuid.UUID, query string, limit int, documentIDs []uuid.UUID) ([]Result, error) {
	f.calls++
	f.tenantID = tenantID
	f.query = query
	f.limit = limit
	f.documentIDs = documentIDs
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
		Content:    "texto",
		Score:      0.82,
	}
	searcher := &fakeSearcher{results: []Result{result}}

	response := serveSearch(searcher, newSearchRequest(testTenantID, `{"query":"consulta"}`))

	require.Equal(t, http.StatusOK, response.Code)
	require.JSONEq(t, `{"results":[{"document_id":"`+testTenantID.String()+`","filename":"manual.pdf","chunk_index":2,"content":"texto","score":0.82}]}`, response.Body.String())
	require.Equal(t, 1, searcher.calls)
	require.Equal(t, testTenantID, searcher.tenantID)
	require.Equal(t, "consulta", searcher.query)
	require.Equal(t, 10, searcher.limit)
	require.Nil(t, searcher.documentIDs)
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
	require.Equal(t, []uuid.UUID{id1, id2}, searcher.documentIDs)

	searcherNull := &fakeSearcher{}
	responseNull := serveSearch(searcherNull, newSearchRequest(testTenantID, `{"query":"consulta","document_ids":null}`))

	require.Equal(t, http.StatusOK, responseNull.Code)
	require.Nil(t, searcherNull.documentIDs)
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
			require.Equal(t, limit, searcher.limit)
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
		{name: "empty document_ids", body: `{"query":"consulta","document_ids":[]}`},
		{name: "invalid document_id uuid", body: `{"query":"consulta","document_ids":["not-a-uuid"]}`},
		{name: "blank document_id", body: `{"query":"consulta","document_ids":[" "]}`},
		{name: "over 50 distinct document_ids", body: `{"query":"consulta","document_ids":[` + strings.Join(over50Distinct, ",") + `]}`},
		{name: "over 50 identical document_ids", body: `{"query":"consulta","document_ids":[` + strings.Join(over50Identical, ",") + `]}`},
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
