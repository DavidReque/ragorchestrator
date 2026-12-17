package search

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/observability"
	"ragorchestrator/internal/query"
)

func TestNewClientRejectsInvalidURLAndTimeout(t *testing.T) {
	for _, value := range []string{"", "not-a-url", "ftp://search:8090", "/relative"} {
		t.Run(value, func(t *testing.T) {
			_, err := NewClient(value, time.Second)
			require.Error(t, err)
		})
	}

	_, err := NewClient("http://search:8090", 0)
	require.Error(t, err)
}

func TestClientSearchSendsTenantQueryAndLimit(t *testing.T) {
	tenantID := uuid.New()
	var gotMethod, gotPath, gotRawBody string
	var gotBody query.InternalRequest
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotMethod = r.Method
		gotPath = r.URL.Path
		raw, err := io.ReadAll(r.Body)
		require.NoError(t, err)
		gotRawBody = string(raw)
		require.NoError(t, json.Unmarshal(raw, &gotBody))
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"results":[{"document_id":"` + tenantID.String() + `","filename":"manual.pdf","chunk_index":2,"page_start":3,"page_end":4,"content":"texto","score":0.82}]}`))
	}))
	defer server.Close()

	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	results, err := client.Search(context.Background(), tenantID, query.Params{Query: "consulta", Limit: 5})

	require.NoError(t, err)
	require.Equal(t, http.MethodPost, gotMethod)
	require.Equal(t, "/internal/search", gotPath)
	require.NotContains(t, gotRawBody, `"document_ids"`)
	require.NotContains(t, gotRawBody, `"min_score"`)
	require.NotContains(t, gotRawBody, `"mode"`)
	require.NotContains(t, gotRawBody, `"rerank"`)
	require.NotContains(t, gotRawBody, `"metadata_filter"`)
	require.Equal(t, query.InternalRequest{TenantID: tenantID, Query: "consulta", Limit: 5}, gotBody)
	require.Equal(t, []Result{{
		DocumentID: tenantID,
		Filename:   "manual.pdf",
		ChunkIndex: 2,
		PageStart:  3,
		PageEnd:    4,
		Content:    "texto",
		Score:      0.82,
	}}, results)
}

func TestClientSearchSendsDocumentIDsWhenProvided(t *testing.T) {
	tenantID := uuid.New()
	docID1 := uuid.New()
	docID2 := uuid.New()
	var gotRawBody string
	var gotBody query.InternalRequest
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, err := io.ReadAll(r.Body)
		require.NoError(t, err)
		gotRawBody = string(raw)
		require.NoError(t, json.Unmarshal(raw, &gotBody))
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"results":[]}`))
	}))
	defer server.Close()

	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	_, err = client.Search(context.Background(), tenantID, query.Params{Query: "consulta", Limit: 5, DocumentIDs: []uuid.UUID{docID1, docID2}, Mode: query.ModeSemantic})

	require.NoError(t, err)
	require.Contains(t, gotRawBody, `"document_ids"`)
	require.Equal(t, []uuid.UUID{docID1, docID2}, gotBody.DocumentIDs)
}

func TestClientSearchSendsMetadataFilterWhenProvided(t *testing.T) {
	tenantID := uuid.New()
	var gotRawBody string
	var gotBody query.InternalRequest
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		raw, err := io.ReadAll(r.Body)
		require.NoError(t, err)
		gotRawBody = string(raw)
		require.NoError(t, json.Unmarshal(raw, &gotBody))
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"results":[]}`))
	}))
	defer server.Close()

	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	filter := map[string]any{"department": "legal", "year": float64(2026)}
	_, err = client.Search(context.Background(), tenantID, query.Params{Query: "consulta", Limit: 5, Mode: query.ModeSemantic, MetadataFilter: filter})

	require.NoError(t, err)
	require.Contains(t, gotRawBody, `"metadata_filter"`)
	require.Equal(t, filter, gotBody.MetadataFilter)
}

func TestClientSearchSendsMinScoreIncludingZeroWhenProvided(t *testing.T) {
	for _, value := range []float64{0.0, 0.75} {
		minScore := value
		tenantID := uuid.New()
		var gotRawBody string
		var gotBody query.InternalRequest
		server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			raw, err := io.ReadAll(r.Body)
			require.NoError(t, err)
			gotRawBody = string(raw)
			require.NoError(t, json.Unmarshal(raw, &gotBody))
			w.Header().Set("Content-Type", "application/json")
			_, _ = w.Write([]byte(`{"results":[]}`))
		}))

		client, err := NewClient(server.URL, time.Second)
		require.NoError(t, err)

		_, err = client.Search(context.Background(), tenantID, query.Params{Query: "consulta", Limit: 5, MinScore: &minScore, Mode: query.ModeSemantic})
		server.Close()

		require.NoError(t, err)
		if minScore == 0.0 {
			require.Contains(t, gotRawBody, `"min_score":0`)
		} else {
			require.Contains(t, gotRawBody, `"min_score":0.75`)
		}
		require.NotNil(t, gotBody.MinScore)
		require.Equal(t, minScore, *gotBody.MinScore)
	}
}

func TestClientSearchSerializesModeWhenSetAndOmitsWhenEmpty(t *testing.T) {
	tests := []struct {
		name      string
		mode      string
		wantField string
	}{
		{name: "empty omitted", mode: ""},
		{name: "semantic", mode: query.ModeSemantic, wantField: `"mode":"semantic"`},
		{name: "hybrid", mode: query.ModeHybrid, wantField: `"mode":"hybrid"`},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			tenantID := uuid.New()
			var gotRawBody string
			var gotBody query.InternalRequest
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				raw, err := io.ReadAll(r.Body)
				require.NoError(t, err)
				gotRawBody = string(raw)
				require.NoError(t, json.Unmarshal(raw, &gotBody))
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(`{"results":[]}`))
			}))
			defer server.Close()

			client, err := NewClient(server.URL, time.Second)
			require.NoError(t, err)

			_, err = client.Search(context.Background(), tenantID, query.Params{Query: "consulta", Limit: 5, Mode: test.mode})

			require.NoError(t, err)
			if test.wantField == "" {
				require.NotContains(t, gotRawBody, `"mode"`)
			} else {
				require.Contains(t, gotRawBody, test.wantField)
			}
			require.Equal(t, test.mode, gotBody.Mode)
		})
	}
}

func TestClientSearchSerializesRerankWhenTrueAndOmitsWhenFalse(t *testing.T) {
	for _, rerank := range []bool{false, true} {
		name := "false omitted"
		if rerank {
			name = "true serialized"
		}
		t.Run(name, func(t *testing.T) {
			tenantID := uuid.New()
			var gotRawBody string
			var gotBody query.InternalRequest
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				raw, err := io.ReadAll(r.Body)
				require.NoError(t, err)
				gotRawBody = string(raw)
				require.NoError(t, json.Unmarshal(raw, &gotBody))
				w.Header().Set("Content-Type", "application/json")
				_, _ = w.Write([]byte(`{"results":[]}`))
			}))
			defer server.Close()

			client, err := NewClient(server.URL, time.Second)
			require.NoError(t, err)

			_, err = client.Search(context.Background(), tenantID, query.Params{Query: "consulta", Limit: 5, Mode: query.ModeSemantic, Rerank: rerank})

			require.NoError(t, err)
			if rerank {
				require.Contains(t, gotRawBody, `"rerank":true`)
			} else {
				require.NotContains(t, gotRawBody, `"rerank"`)
			}
			require.Equal(t, rerank, gotBody.Rerank)
		})
	}
}

func TestClientSearchMapsUpstreamErrors(t *testing.T) {
	tests := []struct {
		name       string
		statusCode int
		wantErr    error
	}{
		{name: "invalid query", statusCode: http.StatusBadRequest, wantErr: ErrInvalidQuery},
		{name: "inactive tenant", statusCode: http.StatusNotFound, wantErr: ErrInactiveTenant},
		{name: "internal error", statusCode: http.StatusInternalServerError, wantErr: ErrUnavailable},
		{name: "unavailable", statusCode: http.StatusServiceUnavailable, wantErr: ErrUnavailable},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				w.WriteHeader(test.statusCode)
			}))
			defer server.Close()
			client, err := NewClient(server.URL, time.Second)
			require.NoError(t, err)

			_, err = client.Search(context.Background(), uuid.New(), query.Params{Query: "consulta", Limit: 10, Mode: query.ModeSemantic})

			require.ErrorIs(t, err, test.wantErr)
		})
	}
}

func TestClientSearchRejectsMalformedResponse(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = w.Write([]byte(`{"results":`))
	}))
	defer server.Close()
	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	_, err = client.Search(context.Background(), uuid.New(), query.Params{Query: "consulta", Limit: 10, Mode: query.ModeSemantic})

	require.ErrorIs(t, err, ErrUnavailable)
}

func TestClientSearchReportsNetworkFailureAndTimeout(t *testing.T) {
	offline := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	offlineURL := offline.URL
	offline.Close()
	client, err := NewClient(offlineURL, time.Second)
	require.NoError(t, err)
	_, err = client.Search(context.Background(), uuid.New(), query.Params{Query: "consulta", Limit: 10, Mode: query.ModeSemantic})
	require.ErrorIs(t, err, ErrUnavailable)

	slow := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		time.Sleep(100 * time.Millisecond)
		w.WriteHeader(http.StatusOK)
	}))
	defer slow.Close()
	client, err = NewClient(slow.URL, 10*time.Millisecond)
	require.NoError(t, err)
	_, err = client.Search(context.Background(), uuid.New(), query.Params{Query: "consulta", Limit: 10, Mode: query.ModeSemantic})
	require.ErrorIs(t, err, ErrUnavailable)
}

func TestClientPingChecksReadyz(t *testing.T) {
	var gotPath string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotPath = r.URL.Path
		w.WriteHeader(http.StatusOK)
	}))
	defer server.Close()
	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	err = client.Ping(context.Background())

	require.NoError(t, err)
	require.Equal(t, "/readyz", gotPath)
}

func TestClientPingReportsUnavailable(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer server.Close()
	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	err = client.Ping(context.Background())

	require.ErrorIs(t, err, ErrUnavailable)
}

func TestClientSearchPropagatesRequestID(t *testing.T) {
	var gotRequestID string
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		gotRequestID = r.Header.Get(observability.HeaderRequestID)
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"results":[]}`))
	}))
	defer server.Close()

	client, err := NewClient(server.URL, time.Second)
	require.NoError(t, err)

	ctx := observability.WithRequestID(context.Background(), "req-search-1")
	_, err = client.Search(ctx, uuid.New(), query.Params{Query: "consulta", Limit: 5, Mode: query.ModeSemantic})

	require.NoError(t, err)
	require.Equal(t, "req-search-1", gotRequestID)
}
