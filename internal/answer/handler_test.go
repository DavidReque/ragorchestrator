package answer

import (
	"context"
	"errors"
	"io"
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

type trackingReadCloser struct {
	reader io.Reader
	closed bool
}

func (t *trackingReadCloser) Read(p []byte) (int, error) {
	return t.reader.Read(p)
}

func (t *trackingReadCloser) Close() error {
	t.closed = true
	return nil
}

type fakeAnswerer struct {
	response       Response
	err            error
	calls          int
	streamBody     *trackingReadCloser
	streamErr      error
	streamCalls    int
	tenantID       uuid.UUID
	query          string
	limit          int
	documentIDs    []uuid.UUID
	minScore       *float64
	mode           string
	rerank         bool
	metadataFilter map[string]any
}

func (f *fakeAnswerer) Answer(_ context.Context, tenantID uuid.UUID, query string, limit int, documentIDs []uuid.UUID, minScore *float64, mode string, rerank bool, metadataFilter map[string]any) (Response, error) {
	f.calls++
	f.tenantID = tenantID
	f.query = query
	f.limit = limit
	f.documentIDs = documentIDs
	f.minScore = minScore
	f.mode = mode
	f.rerank = rerank
	f.metadataFilter = metadataFilter
	return f.response, f.err
}

func (f *fakeAnswerer) AnswerStream(_ context.Context, tenantID uuid.UUID, query string, limit int, documentIDs []uuid.UUID, minScore *float64, mode string, rerank bool, metadataFilter map[string]any) (io.ReadCloser, error) {
	f.streamCalls++
	f.tenantID = tenantID
	f.query = query
	f.limit = limit
	f.documentIDs = documentIDs
	f.minScore = minScore
	f.mode = mode
	f.rerank = rerank
	f.metadataFilter = metadataFilter
	if f.streamErr != nil {
		return nil, f.streamErr
	}
	if f.streamBody == nil {
		f.streamBody = &trackingReadCloser{reader: strings.NewReader("")}
	}
	return f.streamBody, nil
}

var testTenantID = uuid.MustParse("11111111-1111-1111-1111-111111111111")

func newAnswerRequest(tenantID uuid.UUID, body string) *http.Request {
	request := httptest.NewRequest(http.MethodPost, "/answer", strings.NewReader(body))
	request.Header.Set("Content-Type", "application/json")
	if tenantID != uuid.Nil {
		request = request.WithContext(auth.WithTenantID(request.Context(), tenantID))
	}
	return request
}

func serveAnswer(answerer Answerer, request *http.Request) *httptest.ResponseRecorder {
	response := httptest.NewRecorder()
	NewHandler(answerer).ServeHTTP(response, request)
	return response
}

func TestAnswerReturnsGroundedResponseAndPassesArguments(t *testing.T) {
	documentID := uuid.New()
	text := "respuesta [1]"
	answerer := &fakeAnswerer{response: Response{
		Answer: &text,
		Citations: []Citation{{
			ID:         1,
			DocumentID: documentID,
			Filename:   "manual.pdf",
			ChunkIndex: 2,
			PageStart:  3,
			PageEnd:    4,
			Content:    "texto",
			Score:      0.82,
		}},
	}}

	response := serveAnswer(answerer, newAnswerRequest(testTenantID, `{"query":"consulta"}`))

	require.Equal(t, http.StatusOK, response.Code)
	require.JSONEq(t, `{"answer":"respuesta [1]","citations":[{"id":1,"document_id":"`+documentID.String()+`","filename":"manual.pdf","chunk_index":2,"page_start":3,"page_end":4,"content":"texto","score":0.82}]}`, response.Body.String())
	require.Equal(t, 1, answerer.calls)
	require.Equal(t, testTenantID, answerer.tenantID)
	require.Equal(t, "consulta", answerer.query)
	require.Equal(t, 5, answerer.limit)
	require.Nil(t, answerer.documentIDs)
	require.Nil(t, answerer.minScore)
	require.Equal(t, query.ModeSemantic, answerer.mode)
	require.False(t, answerer.rerank)
	require.Nil(t, answerer.metadataFilter)
}

func TestAnswerAcceptsAndDeduplicatesDocumentIDs(t *testing.T) {
	id1 := uuid.MustParse("22222222-2222-2222-2222-222222222222")
	id2 := uuid.MustParse("33333333-3333-3333-3333-333333333333")
	answerer := &fakeAnswerer{}

	response := serveAnswer(answerer, newAnswerRequest(
		testTenantID,
		`{"query":"consulta","document_ids":["`+id1.String()+`","`+id2.String()+`","`+id1.String()+`"]}`,
	))

	require.Equal(t, http.StatusOK, response.Code)
	require.Equal(t, []uuid.UUID{id1, id2}, answerer.documentIDs)

	answererNull := &fakeAnswerer{}
	responseNull := serveAnswer(answererNull, newAnswerRequest(testTenantID, `{"query":"consulta","document_ids":null}`))

	require.Equal(t, http.StatusOK, responseNull.Code)
	require.Nil(t, answererNull.documentIDs)
}

func TestAnswerAcceptsMetadataFilter(t *testing.T) {
	docID := uuid.MustParse("22222222-2222-2222-2222-222222222222")
	wantFilter := map[string]any{
		"department": "legal",
		"year":       float64(2026),
		"active":     true,
	}

	t.Run("json response", func(t *testing.T) {
		answerer := &fakeAnswerer{}
		body := `{"query":"consulta","document_ids":["` + docID.String() + `"],"metadata_filter":{"department":"legal","year":2026,"active":true}}`
		response := serveAnswer(answerer, newAnswerRequest(testTenantID, body))

		require.Equal(t, http.StatusOK, response.Code)
		require.Equal(t, 1, answerer.calls)
		require.Equal(t, []uuid.UUID{docID}, answerer.documentIDs)
		require.Equal(t, wantFilter, answerer.metadataFilter)
	})

	t.Run("streaming response", func(t *testing.T) {
		answerer := &fakeAnswerer{}
		body := `{"query":"consulta","stream":true,"metadata_filter":{"department":"legal","year":2026,"active":true}}`
		response := serveAnswer(answerer, newAnswerRequest(testTenantID, body))

		require.Equal(t, http.StatusOK, response.Code)
		require.Equal(t, 1, answerer.streamCalls)
		require.Equal(t, wantFilter, answerer.metadataFilter)
	})

	for _, nullBody := range []string{
		`{"query":"consulta"}`,
		`{"query":"consulta","metadata_filter":null}`,
	} {
		a := &fakeAnswerer{}
		resp := serveAnswer(a, newAnswerRequest(testTenantID, nullBody))
		require.Equal(t, http.StatusOK, resp.Code)
		require.Nil(t, a.metadataFilter)
	}
}

func TestAnswerRejectsUnauthenticatedContext(t *testing.T) {
	answerer := &fakeAnswerer{}
	response := serveAnswer(answerer, newAnswerRequest(uuid.Nil, `{"query":"consulta"}`))

	require.Equal(t, http.StatusUnauthorized, response.Code)
	require.JSONEq(t, `{"error":"unauthorized"}`, response.Body.String())
	require.Zero(t, answerer.calls)
}

func TestAnswerAcceptsLimitRange(t *testing.T) {
	for _, limit := range []int{1, 10} {
		t.Run(strconv.Itoa(limit), func(t *testing.T) {
			answerer := &fakeAnswerer{}
			response := serveAnswer(answerer, newAnswerRequest(testTenantID, `{"query":"consulta","limit":`+strconv.Itoa(limit)+`}`))

			require.Equal(t, http.StatusOK, response.Code)
			require.Equal(t, limit, answerer.limit)
		})
	}
}

func TestAnswerAcceptsMinScoreRange(t *testing.T) {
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
			answerer := &fakeAnswerer{}
			response := serveAnswer(answerer, newAnswerRequest(testTenantID, `{"query":"consulta","min_score":`+test.raw+`}`))

			require.Equal(t, http.StatusOK, response.Code)
			if test.want == nil {
				require.Nil(t, answerer.minScore)
			} else {
				require.NotNil(t, answerer.minScore)
				require.Equal(t, *test.want, *answerer.minScore)
			}
		})
	}
}

func TestAnswerAcceptsMode(t *testing.T) {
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
			answerer := &fakeAnswerer{}
			response := serveAnswer(answerer, newAnswerRequest(testTenantID, test.body))

			require.Equal(t, http.StatusOK, response.Code)
			require.Equal(t, 1, answerer.calls)
			require.Equal(t, test.want, answerer.mode)
		})
	}
}

func TestAnswerAcceptsRerank(t *testing.T) {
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
			answerer := &fakeAnswerer{}
			response := serveAnswer(answerer, newAnswerRequest(testTenantID, test.body))

			require.Equal(t, http.StatusOK, response.Code)
			require.Equal(t, 1, answerer.calls)
			require.Equal(t, test.want, answerer.rerank)
		})
	}
}

func TestAnswerRejectsInvalidRequests(t *testing.T) {
	over50Identical := make([]string, 51)
	for i := range over50Identical {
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
		{name: "limit over maximum", body: `{"query":"consulta","limit":11}`},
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
		{name: "empty document_ids", body: `{"query":"consulta","document_ids":[]}`},
		{name: "invalid document_id uuid", body: `{"query":"consulta","document_ids":["not-a-uuid"]}`},
		{name: "blank document_id", body: `{"query":"consulta","document_ids":["   "]}`},
		{name: "over 50 document_ids", body: `{"query":"consulta","document_ids":[` + strings.Join(over50Identical, ",") + `]}`},
		{name: "empty metadata_filter", body: `{"query":"consulta","metadata_filter":{}}`},
		{name: "empty metadata_filter with stream", body: `{"query":"consulta","stream":true,"metadata_filter":{}}`},
		{name: "null value in metadata_filter", body: `{"query":"consulta","metadata_filter":{"department":null}}`},
		{name: "nested object in metadata_filter", body: `{"query":"consulta","metadata_filter":{"department":{"name":"legal"}}}`},
		{name: "array in metadata_filter", body: `{"query":"consulta","metadata_filter":{"tags":["legal"]}}`},
		{name: "non-object metadata_filter", body: `{"query":"consulta","metadata_filter":"legal"}`},
		{name: "body over 16 KiB", body: `{"query":"` + strings.Repeat("a", 17*1024) + `"}`},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			answerer := &fakeAnswerer{}
			response := serveAnswer(answerer, newAnswerRequest(testTenantID, test.body))

			require.Equal(t, http.StatusBadRequest, response.Code)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
			require.Zero(t, answerer.calls)
		})
	}
}

func TestAnswerReturnsNullAnswerAndEmptyCitations(t *testing.T) {
	answerer := &fakeAnswerer{}

	response := serveAnswer(answerer, newAnswerRequest(testTenantID, `{"query":"consulta"}`))

	require.Equal(t, http.StatusOK, response.Code)
	require.JSONEq(t, `{"answer":null,"citations":[]}`, response.Body.String())
}

func TestAnswerMapsAnswererErrors(t *testing.T) {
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
			response := serveAnswer(&fakeAnswerer{err: test.err}, newAnswerRequest(testTenantID, `{"query":"consulta"}`))

			require.Equal(t, test.wantStatus, response.Code)
			require.JSONEq(t, `{"error":"`+test.wantError+`"}`, response.Body.String())
			require.NotContains(t, response.Body.String(), "secret detail")
		})
	}
}

func TestAnswerStreamTrueProxiesSSEAndClosesUpstream(t *testing.T) {
	wantSSE := "event: delta\ndata: {\"delta\":\"hola \"}\n\nevent: done\ndata: {\"answer\":\"hola [1]\",\"citations\":[]}\n\n"
	upstream := &trackingReadCloser{reader: strings.NewReader(wantSSE)}
	answerer := &fakeAnswerer{streamBody: upstream}

	response := serveAnswer(answerer, newAnswerRequest(testTenantID, `{"query":"consulta","limit":3,"mode":"hybrid","rerank":true,"stream":true}`))

	require.Equal(t, http.StatusOK, response.Code)
	require.Equal(t, "text/event-stream; charset=utf-8", response.Header().Get("Content-Type"))
	require.Equal(t, "no-cache", response.Header().Get("Cache-Control"))
	require.Equal(t, "no", response.Header().Get("X-Accel-Buffering"))
	require.Equal(t, wantSSE, response.Body.String())
	require.True(t, response.Flushed)
	require.True(t, upstream.closed)
	require.Equal(t, 1, answerer.streamCalls)
	require.Zero(t, answerer.calls)
	require.Equal(t, testTenantID, answerer.tenantID)
	require.Equal(t, "consulta", answerer.query)
	require.Equal(t, 3, answerer.limit)
	require.Equal(t, query.ModeHybrid, answerer.mode)
	require.True(t, answerer.rerank)
}

func TestAnswerStreamFalseAndNullReturnJSON(t *testing.T) {
	for _, body := range []string{
		`{"query":"consulta","stream":false}`,
		`{"query":"consulta","stream":null}`,
	} {
		text := "respuesta [1]"
		answerer := &fakeAnswerer{response: Response{Answer: &text}}

		response := serveAnswer(answerer, newAnswerRequest(testTenantID, body))

		require.Equal(t, http.StatusOK, response.Code)
		require.Contains(t, response.Header().Get("Content-Type"), "application/json")
		require.JSONEq(t, `{"answer":"respuesta [1]","citations":[]}`, response.Body.String())
		require.Equal(t, 1, answerer.calls)
		require.Zero(t, answerer.streamCalls)
	}
}

func TestAnswerRejectsInvalidStreamTypes(t *testing.T) {
	for _, body := range []string{
		`{"query":"consulta","stream":"true"}`,
		`{"query":"consulta","stream":1}`,
	} {
		answerer := &fakeAnswerer{}

		response := serveAnswer(answerer, newAnswerRequest(testTenantID, body))

		require.Equal(t, http.StatusBadRequest, response.Code)
		require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
		require.Zero(t, answerer.calls)
		require.Zero(t, answerer.streamCalls)
	}
}

func TestAnswerStreamMapsErrorsToJSON(t *testing.T) {
	tests := []struct {
		name       string
		err        error
		wantStatus int
		wantError  string
	}{
		{name: "invalid query", err: ErrInvalidQuery, wantStatus: http.StatusBadRequest, wantError: "bad_request"},
		{name: "inactive tenant", err: ErrInactiveTenant, wantStatus: http.StatusNotFound, wantError: "tenant_inactive"},
		{name: "unavailable", err: ErrUnavailable, wantStatus: http.StatusServiceUnavailable, wantError: "service_unavailable"},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			response := serveAnswer(&fakeAnswerer{streamErr: test.err}, newAnswerRequest(testTenantID, `{"query":"consulta","stream":true}`))

			require.Equal(t, test.wantStatus, response.Code)
			require.Contains(t, response.Header().Get("Content-Type"), "application/json")
			require.JSONEq(t, `{"error":"`+test.wantError+`"}`, response.Body.String())
		})
	}
}
