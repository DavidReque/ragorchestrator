package documents

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/observability"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

var testTenantID = uuid.MustParse("11111111-1111-1111-1111-111111111111")

type fakeDocumentRepository struct {
	listDocumentsFunc          func(ctx context.Context, tenantID uuid.UUID, limit int, metadataFilter map[string]any) ([]store.DocumentSummary, error)
	getDocumentFunc            func(ctx context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error)
	updateDocumentMetadataFunc func(ctx context.Context, tenantID, documentID uuid.UUID, metadata map[string]any) (store.DocumentDetail, error)
	deleteTerminalDocument     func(ctx context.Context, tenantID, documentID uuid.UUID) (string, error)
	retryFailedDocument        func(ctx context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error)

	listCalls   []listCall
	getCalls    []getCall
	updateCalls []updateCall
	deleteCalls []deleteCall
	retryCalls  []getCall
}

type listCall struct {
	tenantID       uuid.UUID
	limit          int
	metadataFilter map[string]any
}

type updateCall struct {
	tenantID   uuid.UUID
	documentID uuid.UUID
	metadata   map[string]any
}

type getCall struct {
	tenantID   uuid.UUID
	documentID uuid.UUID
}

type deleteCall struct {
	tenantID   uuid.UUID
	documentID uuid.UUID
}

var _ store.DocumentRepository = (*fakeDocumentRepository)(nil)

func (r *fakeDocumentRepository) ListDocuments(ctx context.Context, tenantID uuid.UUID, limit int, metadataFilter map[string]any) ([]store.DocumentSummary, error) {
	r.listCalls = append(r.listCalls, listCall{tenantID: tenantID, limit: limit, metadataFilter: metadataFilter})
	if r.listDocumentsFunc != nil {
		return r.listDocumentsFunc(ctx, tenantID, limit, metadataFilter)
	}
	return nil, nil
}

func (r *fakeDocumentRepository) GetDocument(ctx context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error) {
	r.getCalls = append(r.getCalls, getCall{tenantID: tenantID, documentID: documentID})
	if r.getDocumentFunc != nil {
		return r.getDocumentFunc(ctx, tenantID, documentID)
	}
	return store.DocumentDetail{}, nil
}

func (r *fakeDocumentRepository) UpdateDocumentMetadata(ctx context.Context, tenantID, documentID uuid.UUID, metadata map[string]any) (store.DocumentDetail, error) {
	r.updateCalls = append(r.updateCalls, updateCall{tenantID: tenantID, documentID: documentID, metadata: metadata})
	if r.updateDocumentMetadataFunc != nil {
		return r.updateDocumentMetadataFunc(ctx, tenantID, documentID, metadata)
	}
	return store.DocumentDetail{}, nil
}

func (r *fakeDocumentRepository) DeleteTerminalDocument(ctx context.Context, tenantID, documentID uuid.UUID) (string, error) {
	r.deleteCalls = append(r.deleteCalls, deleteCall{tenantID: tenantID, documentID: documentID})
	if r.deleteTerminalDocument != nil {
		return r.deleteTerminalDocument(ctx, tenantID, documentID)
	}
	return "", nil
}

func (r *fakeDocumentRepository) RetryFailedDocument(ctx context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error) {
	r.retryCalls = append(r.retryCalls, getCall{tenantID: tenantID, documentID: documentID})
	if r.retryFailedDocument != nil {
		return r.retryFailedDocument(ctx, tenantID, documentID)
	}
	return store.DocumentDetail{}, errors.New("not implemented")
}

type fakeStorage struct {
	deleteErr    error
	deletedPaths []string
}

var _ storage.Storage = (*fakeStorage)(nil)

func (s *fakeStorage) SaveDocument(_ context.Context, _ io.Reader, _, _ string, _ int64) (storage.StoredFile, error) {
	return storage.StoredFile{}, errors.New("not implemented")
}

func (s *fakeStorage) Delete(_ context.Context, path string) error {
	s.deletedPaths = append(s.deletedPaths, path)
	return s.deleteErr
}

func newDocumentsRequest(t *testing.T, method, target string, tenantID uuid.UUID) *http.Request {
	t.Helper()
	return newDocumentsRequestWithBody(t, method, target, "", tenantID)
}

func newDocumentsRequestWithBody(t *testing.T, method, target, body string, tenantID uuid.UUID) *http.Request {
	t.Helper()
	var bodyReader io.Reader
	if body != "" {
		bodyReader = strings.NewReader(body)
	}
	req := httptest.NewRequest(method, target, bodyReader)
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	if tenantID != uuid.Nil {
		req = req.WithContext(auth.WithTenantID(req.Context(), tenantID))
	}
	return req
}

func requireJSONResponse(t *testing.T, response *httptest.ResponseRecorder) {
	t.Helper()
	require.True(t, strings.HasPrefix(response.Header().Get("Content-Type"), "application/json"))
}

func TestDocumentsHandlerRejectsUnauthenticatedRequests(t *testing.T) {
	handler := NewHandler(&fakeDocumentRepository{}, &fakeStorage{}, nil)

	tests := []struct {
		name   string
		method string
		target string
	}{
		{name: "list documents", method: http.MethodGet, target: "/documents"},
		{name: "get document", method: http.MethodGet, target: "/documents/" + uuid.NewString()},
		{name: "patch document", method: http.MethodPatch, target: "/documents/" + uuid.NewString()},
		{name: "delete document", method: http.MethodDelete, target: "/documents/" + uuid.NewString()},
		{name: "retry document", method: http.MethodPost, target: "/documents/" + uuid.NewString() + "/retry"},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			req := newDocumentsRequest(t, tc.method, tc.target, uuid.Nil)
			response := httptest.NewRecorder()

			handler.ServeHTTP(response, req)

			require.Equal(t, http.StatusUnauthorized, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"unauthorized"}`, response.Body.String())
		})
	}
}

func TestListDocumentsUsesDefaultLimitAndReturnsDocuments(t *testing.T) {
	repo := &fakeDocumentRepository{
		listDocumentsFunc: func(_ context.Context, _ uuid.UUID, limit int, _ map[string]any) ([]store.DocumentSummary, error) {
			return []store.DocumentSummary{
				{ID: uuid.MustParse("22222222-2222-2222-2222-222222222222"), OriginalFilename: "a.pdf", PipelineStatus: store.PipelineStatusReady},
			}, nil
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"documents":[{"id":"22222222-2222-2222-2222-222222222222","filename":"a.pdf","content_type":"","status":"","pipeline_status":"ready","metadata":{},"error_message":null,"created_at":"0001-01-01T00:00:00Z","updated_at":"0001-01-01T00:00:00Z"}]}`, response.Body.String())
	require.Len(t, repo.listCalls, 1)
	require.Equal(t, 20, repo.listCalls[0].limit)
	require.Nil(t, repo.listCalls[0].metadataFilter)
}

func TestListDocumentsReturnsEmptyArray(t *testing.T) {
	repo := &fakeDocumentRepository{
		listDocumentsFunc: func(_ context.Context, _ uuid.UUID, _ int, _ map[string]any) ([]store.DocumentSummary, error) {
			return []store.DocumentSummary{}, nil
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusOK, response.Code)
	require.JSONEq(t, `{"documents":[]}`, response.Body.String())
}

func TestListDocumentsPassesExplicitLimit(t *testing.T) {
	repo := &fakeDocumentRepository{}
	handler := NewHandler(repo, &fakeStorage{}, nil)

	t.Run("limit one", func(t *testing.T) {
		req := newDocumentsRequest(t, http.MethodGet, "/documents?limit=1", testTenantID)
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, req)
		require.Equal(t, http.StatusOK, response.Code)
		require.Equal(t, 1, repo.listCalls[len(repo.listCalls)-1].limit)
	})

	t.Run("limit one hundred", func(t *testing.T) {
		req := newDocumentsRequest(t, http.MethodGet, "/documents?limit=100", testTenantID)
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, req)
		require.Equal(t, http.StatusOK, response.Code)
		require.Equal(t, 100, repo.listCalls[len(repo.listCalls)-1].limit)
	})
}

func TestListDocumentsRejectsInvalidQueryStrings(t *testing.T) {
	tests := []struct {
		target string
	}{
		{target: "/documents?limit=0"},
		{target: "/documents?limit=101"},
		{target: "/documents?limit=-5"},
		{target: "/documents?limit=abc"},
		{target: "/documents?limit="},
		{target: "/documents?unknown=1"},
		{target: "/documents?limit=10&extra=2"},
	}

	for _, tc := range tests {
		t.Run(tc.target, func(t *testing.T) {
			repo := &fakeDocumentRepository{}
			handler := NewHandler(repo, &fakeStorage{}, nil)
			req := newDocumentsRequest(t, http.MethodGet, tc.target, testTenantID)
			response := httptest.NewRecorder()

			handler.ServeHTTP(response, req)

			require.Equal(t, http.StatusBadRequest, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
			require.Empty(t, repo.listCalls)
		})
	}
}

func TestListDocumentsReturnsServiceUnavailableOnRepositoryError(t *testing.T) {
	repo := &fakeDocumentRepository{
		listDocumentsFunc: func(_ context.Context, _ uuid.UUID, _ int, _ map[string]any) ([]store.DocumentSummary, error) {
			return nil, errors.New("database down")
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusServiceUnavailable, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"service_unavailable"}`, response.Body.String())
}

func TestGetDocumentRejectsInvalidUUID(t *testing.T) {
	repo := &fakeDocumentRepository{}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents/not-a-uuid", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusBadRequest, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
	require.Empty(t, repo.getCalls)
}

func TestGetDocumentReturnsNotFound(t *testing.T) {
	repo := &fakeDocumentRepository{
		getDocumentFunc: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{}, store.ErrDocumentNotFound
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents/"+uuid.NewString(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNotFound, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"document_not_found"}`, response.Body.String())
}

func TestGetDocumentReturnsServiceUnavailableOnRepositoryError(t *testing.T) {
	repo := &fakeDocumentRepository{
		getDocumentFunc: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{}, errors.New("database down")
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents/"+uuid.NewString(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusServiceUnavailable, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"service_unavailable"}`, response.Body.String())
}

func TestGetDocumentReturnsDetail(t *testing.T) {
	errMsg := "parse failed"
	parserVersion := "v1"
	processedAt := time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC)
	taskID := uuid.MustParse("33333333-3333-3333-3333-333333333333")
	updatedAt := time.Date(2026, 2, 3, 4, 5, 6, 0, time.UTC)
	docID := uuid.MustParse("44444444-4444-4444-4444-444444444444")

	repo := &fakeDocumentRepository{
		getDocumentFunc: func(_ context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error) {
			require.Equal(t, testTenantID, tenantID)
			require.Equal(t, docID, documentID)
			return store.DocumentDetail{
				ID:               docID,
				TenantID:         testTenantID,
				OriginalFilename: "report.pdf",
				ContentType:      "application/pdf",
				SizeBytes:        1234,
				ChecksumSHA256:   strings.Repeat("a", 64),
				StoragePath:      "/uploads/secret.pdf",
				Status:           store.DocumentStatusFailed,
				PipelineStatus:   store.PipelineStatusFailed,
				ErrorMessage:     &errMsg,
				ParserVersion:    &parserVersion,
				PageCount:        5,
				ChunkCount:       10,
				EmbeddingCount:   10,
				ProcessedAt:      &processedAt,
				Stages: store.DocumentStages{
					Parse: store.TaskStage{
						TaskID:       &taskID,
						Status:       store.TaskStatusFailed,
						Attempts:     1,
						ErrorMessage: &errMsg,
						UpdatedAt:    &updatedAt,
					},
				},
				CreatedAt: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC),
				UpdatedAt: time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC),
			}, nil
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents/"+docID.String(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	body := response.Body.String()
	require.Contains(t, body, `"id":"44444444-4444-4444-4444-444444444444"`)
	require.Contains(t, body, `"filename":"report.pdf"`)
	require.Contains(t, body, `"content_type":"application/pdf"`)
	require.Contains(t, body, `"size_bytes":1234`)
	require.Contains(t, body, fmt.Sprintf(`"checksum_sha256":"%s"`, strings.Repeat("a", 64)))
	require.Contains(t, body, `"status":"failed"`)
	require.Contains(t, body, `"pipeline_status":"failed"`)
	require.Contains(t, body, `"page_count":5`)
	require.Contains(t, body, `"chunk_count":10`)
	require.Contains(t, body, `"embedding_count":10`)
	require.Contains(t, body, `"parser_version":"v1"`)
	require.Contains(t, body, `"error_message":"parse failed"`)
	require.Contains(t, body, `"created_at":"2026-01-01T00:00:00Z"`)
	require.Contains(t, body, `"updated_at":"2026-01-02T00:00:00Z"`)
	require.Contains(t, body, `"processed_at":"2026-01-02T03:04:05Z"`)
	require.Contains(t, body, `"stages":{`)
	require.Contains(t, body, `"parse":{`)
	require.Contains(t, body, `"task_id":"33333333-3333-3333-3333-333333333333"`)
	require.Contains(t, body, `"status":"failed"`)
	require.Contains(t, body, `"attempts":1`)
	require.Contains(t, body, `"updated_at":"2026-02-03T04:05:06Z"`)
	require.NotContains(t, body, `"storage_path"`)
}

func TestListDocumentsReturnsMetadataAndFiltersByMetadataParam(t *testing.T) {
	repo := &fakeDocumentRepository{
		listDocumentsFunc: func(_ context.Context, _ uuid.UUID, limit int, metadataFilter map[string]any) ([]store.DocumentSummary, error) {
			require.Equal(t, 20, limit)
			require.Equal(t, map[string]any{"department": "legal"}, metadataFilter)
			return []store.DocumentSummary{
				{
					ID:               uuid.MustParse("22222222-2222-2222-2222-222222222222"),
					OriginalFilename: "a.pdf",
					PipelineStatus:   store.PipelineStatusReady,
					Metadata:         map[string]any{"department": "legal"},
				},
				{
					ID:               uuid.MustParse("33333333-3333-3333-3333-333333333333"),
					OriginalFilename: "b.pdf",
					PipelineStatus:   store.PipelineStatusReady,
				},
			}, nil
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, `/documents?metadata=%7B%22department%22%3A%22legal%22%7D`, testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"documents":[{"id":"22222222-2222-2222-2222-222222222222","filename":"a.pdf","content_type":"","status":"","pipeline_status":"ready","metadata":{"department":"legal"},"error_message":null,"created_at":"0001-01-01T00:00:00Z","updated_at":"0001-01-01T00:00:00Z"},{"id":"33333333-3333-3333-3333-333333333333","filename":"b.pdf","content_type":"","status":"","pipeline_status":"ready","metadata":{},"error_message":null,"created_at":"0001-01-01T00:00:00Z","updated_at":"0001-01-01T00:00:00Z"}]}`, response.Body.String())
}

func TestListDocumentsRejectsInvalidMetadataQueryParam(t *testing.T) {
	targets := []string{
		`/documents?metadata=%7B%7D`,
		`/documents?metadata=not-json`,
		`/documents?metadata=%7B%22a%22%3A1%7D&metadata=%7B%22b%22%3A2%7D`,
		`/documents?unknown=1`,
	}

	for _, target := range targets {
		t.Run(target, func(t *testing.T) {
			repo := &fakeDocumentRepository{}
			handler := NewHandler(repo, &fakeStorage{}, nil)
			req := newDocumentsRequest(t, http.MethodGet, target, testTenantID)
			response := httptest.NewRecorder()

			handler.ServeHTTP(response, req)

			require.Equal(t, http.StatusBadRequest, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
			require.Empty(t, repo.listCalls)
		})
	}
}

func TestGetDocumentReturnsMetadata(t *testing.T) {
	docID := uuid.MustParse("44444444-4444-4444-4444-444444444444")
	repo := &fakeDocumentRepository{
		getDocumentFunc: func(_ context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{
				ID:             docID,
				TenantID:       tenantID,
				Status:         store.DocumentStatusCompleted,
				PipelineStatus: store.PipelineStatusReady,
				Metadata:       map[string]any{"department": "legal", "year": float64(2026)},
			}, nil
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodGet, "/documents/"+docID.String(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.Contains(t, response.Body.String(), `"metadata":{"department":"legal","year":2026}`)
}

func TestPatchDocumentMetadataSuccess(t *testing.T) {
	docID := uuid.MustParse("44444444-4444-4444-4444-444444444444")

	t.Run("updates metadata while processing", func(t *testing.T) {
		repo := &fakeDocumentRepository{
			updateDocumentMetadataFunc: func(_ context.Context, tenantID, documentID uuid.UUID, docMetadata map[string]any) (store.DocumentDetail, error) {
				require.Equal(t, testTenantID, tenantID)
				require.Equal(t, docID, documentID)
				require.Equal(t, map[string]any{"env": "prod"}, docMetadata)
				return store.DocumentDetail{
					ID:             docID,
					TenantID:       tenantID,
					Status:         store.DocumentStatusPending,
					PipelineStatus: store.PipelineStatusProcessing,
					Metadata:       docMetadata,
				}, nil
			},
		}
		handler := NewHandler(repo, &fakeStorage{}, nil)
		req := newDocumentsRequestWithBody(t, http.MethodPatch, "/documents/"+docID.String(), `{"metadata":{"env":"prod"}}`, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusOK, response.Code)
		requireJSONResponse(t, response)
		require.Contains(t, response.Body.String(), `"pipeline_status":"processing"`)
		require.Contains(t, response.Body.String(), `"metadata":{"env":"prod"}`)
	})

	t.Run("clears metadata with empty object", func(t *testing.T) {
		repo := &fakeDocumentRepository{
			updateDocumentMetadataFunc: func(_ context.Context, _ uuid.UUID, _ uuid.UUID, docMetadata map[string]any) (store.DocumentDetail, error) {
				require.NotNil(t, docMetadata)
				require.Empty(t, docMetadata)
				return store.DocumentDetail{
					ID:             docID,
					Status:         store.DocumentStatusCompleted,
					PipelineStatus: store.PipelineStatusReady,
					Metadata:       map[string]any{},
				}, nil
			},
		}
		handler := NewHandler(repo, &fakeStorage{}, nil)
		req := newDocumentsRequestWithBody(t, http.MethodPatch, "/documents/"+docID.String(), `{"metadata":{}}`, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusOK, response.Code)
		requireJSONResponse(t, response)
		require.Contains(t, response.Body.String(), `"metadata":{}`)
	})
}

func TestPatchDocumentMetadataErrors(t *testing.T) {
	docID := uuid.MustParse("44444444-4444-4444-4444-444444444444")

	t.Run("bad requests", func(t *testing.T) {
		cases := []struct {
			name   string
			target string
			body   string
		}{
			{name: "invalid UUID", target: "/documents/not-a-uuid", body: `{"metadata":{"a":"b"}}`},
			{name: "missing metadata field", target: "/documents/" + docID.String(), body: `{}`},
			{name: "null metadata", target: "/documents/" + docID.String(), body: `{"metadata":null}`},
			{name: "nested metadata value", target: "/documents/" + docID.String(), body: `{"metadata":{"a":{"b":1}}}`},
			{name: "unknown field", target: "/documents/" + docID.String(), body: `{"metadata":{"a":"b"},"extra":1}`},
		}

		for _, tc := range cases {
			t.Run(tc.name, func(t *testing.T) {
				repo := &fakeDocumentRepository{}
				handler := NewHandler(repo, &fakeStorage{}, nil)
				req := newDocumentsRequestWithBody(t, http.MethodPatch, tc.target, tc.body, testTenantID)
				response := httptest.NewRecorder()

				handler.ServeHTTP(response, req)

				require.Equal(t, http.StatusBadRequest, response.Code)
				requireJSONResponse(t, response)
				require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
				require.Empty(t, repo.updateCalls)
			})
		}
	})

	t.Run("not found", func(t *testing.T) {
		repo := &fakeDocumentRepository{
			updateDocumentMetadataFunc: func(_ context.Context, _ uuid.UUID, _ uuid.UUID, _ map[string]any) (store.DocumentDetail, error) {
				return store.DocumentDetail{}, store.ErrDocumentNotFound
			},
		}
		handler := NewHandler(repo, &fakeStorage{}, nil)
		req := newDocumentsRequestWithBody(t, http.MethodPatch, "/documents/"+docID.String(), `{"metadata":{"a":"b"}}`, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusNotFound, response.Code)
		requireJSONResponse(t, response)
		require.JSONEq(t, `{"error":"document_not_found"}`, response.Body.String())
	})

	t.Run("repository error", func(t *testing.T) {
		repo := &fakeDocumentRepository{
			updateDocumentMetadataFunc: func(_ context.Context, _ uuid.UUID, _ uuid.UUID, _ map[string]any) (store.DocumentDetail, error) {
				return store.DocumentDetail{}, errors.New("database down")
			},
		}
		handler := NewHandler(repo, &fakeStorage{}, nil)
		req := newDocumentsRequestWithBody(t, http.MethodPatch, "/documents/"+docID.String(), `{"metadata":{"a":"b"}}`, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusServiceUnavailable, response.Code)
		requireJSONResponse(t, response)
		require.JSONEq(t, `{"error":"service_unavailable"}`, response.Body.String())
	})
}

func TestDeleteDocumentRejectsInvalidUUID(t *testing.T) {
	repo := &fakeDocumentRepository{}
	fileStorage := &fakeStorage{}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/not-a-uuid", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusBadRequest, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
	require.Empty(t, repo.deleteCalls)
	require.Empty(t, fileStorage.deletedPaths)
}

func TestDeleteDocumentReturnsNotFound(t *testing.T) {
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (string, error) {
			return "", store.ErrDocumentNotFound
		},
	}
	fileStorage := &fakeStorage{}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+uuid.NewString(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNotFound, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"document_not_found"}`, response.Body.String())
	require.Empty(t, fileStorage.deletedPaths)
}

func TestDeleteDocumentReturnsProcessing(t *testing.T) {
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (string, error) {
			return "", store.ErrDocumentProcessing
		},
	}
	fileStorage := &fakeStorage{}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+uuid.NewString(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusConflict, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"document_processing"}`, response.Body.String())
	require.Empty(t, fileStorage.deletedPaths)
}

func TestDeleteDocumentReturnsServiceUnavailableOnRepositoryError(t *testing.T) {
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (string, error) {
			return "", errors.New("database down")
		},
	}
	fileStorage := &fakeStorage{}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+uuid.NewString(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusServiceUnavailable, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"service_unavailable"}`, response.Body.String())
	require.Empty(t, fileStorage.deletedPaths)
}

func TestDeleteTerminalDocumentCallsStorageDelete(t *testing.T) {
	docID := uuid.MustParse("55555555-5555-5555-5555-555555555555")
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, tenantID, documentID uuid.UUID) (string, error) {
			require.Equal(t, testTenantID, tenantID)
			require.Equal(t, docID, documentID)
			return "/uploads/55555555-5555-5555-5555-555555555555.pdf", nil
		},
	}
	fileStorage := &fakeStorage{}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+docID.String(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNoContent, response.Code)
	require.Empty(t, response.Body.String())
	require.Len(t, fileStorage.deletedPaths, 1)
	require.Equal(t, "/uploads/55555555-5555-5555-5555-555555555555.pdf", fileStorage.deletedPaths[0])
}

func TestDeleteDocumentIgnoresStorageNotExist(t *testing.T) {
	docID := uuid.MustParse("66666666-6666-6666-6666-666666666666")
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (string, error) {
			return "/uploads/missing.pdf", nil
		},
	}
	fileStorage := &fakeStorage{deleteErr: os.ErrNotExist}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+docID.String(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNoContent, response.Code)
	require.Empty(t, response.Body.String())
}

func TestDeleteDocumentIgnoresStorageErrorAfterDBDeletion(t *testing.T) {
	docID := uuid.MustParse("77777777-7777-7777-7777-777777777777")
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (string, error) {
			return "/uploads/locked.pdf", nil
		},
	}
	fileStorage := &fakeStorage{deleteErr: errors.New("permission denied")}
	handler := NewHandler(repo, fileStorage, nil)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+docID.String(), testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNoContent, response.Code)
	require.Empty(t, response.Body.String())
}

func TestRetryDocumentRejectsInvalidUUID(t *testing.T) {
	repo := &fakeDocumentRepository{}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodPost, "/documents/not-a-uuid/retry", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusBadRequest, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
	require.Empty(t, repo.retryCalls)
}

func TestRetryDocumentReturnsNotFound(t *testing.T) {
	repo := &fakeDocumentRepository{
		retryFailedDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{}, store.ErrDocumentNotFound
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodPost, "/documents/"+uuid.NewString()+"/retry", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNotFound, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"document_not_found"}`, response.Body.String())
}

func TestRetryDocumentReturnsProcessing(t *testing.T) {
	repo := &fakeDocumentRepository{
		retryFailedDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{}, store.ErrDocumentProcessing
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodPost, "/documents/"+uuid.NewString()+"/retry", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusConflict, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"document_processing"}`, response.Body.String())
}

func TestRetryDocumentReturnsAlreadyReady(t *testing.T) {
	repo := &fakeDocumentRepository{
		retryFailedDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{}, store.ErrDocumentAlreadyReady
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodPost, "/documents/"+uuid.NewString()+"/retry", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusConflict, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"document_already_ready"}`, response.Body.String())
}

func TestRetryDocumentReturnsServiceUnavailableOnRepositoryError(t *testing.T) {
	repo := &fakeDocumentRepository{
		retryFailedDocument: func(_ context.Context, _ uuid.UUID, _ uuid.UUID) (store.DocumentDetail, error) {
			return store.DocumentDetail{}, errors.New("database down")
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodPost, "/documents/"+uuid.NewString()+"/retry", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusServiceUnavailable, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"service_unavailable"}`, response.Body.String())
}

func TestRetryDocumentReturnsUpdatedDetail(t *testing.T) {
	docID := uuid.MustParse("88888888-8888-8888-8888-888888888888")
	taskID := uuid.MustParse("99999999-9999-9999-9999-999999999999")
	updatedAt := time.Date(2026, 3, 4, 5, 6, 7, 0, time.UTC)

	repo := &fakeDocumentRepository{
		retryFailedDocument: func(_ context.Context, tenantID, documentID uuid.UUID) (store.DocumentDetail, error) {
			require.Equal(t, testTenantID, tenantID)
			require.Equal(t, docID, documentID)
			return store.DocumentDetail{
				ID:               docID,
				TenantID:         testTenantID,
				OriginalFilename: "report.pdf",
				ContentType:      "application/pdf",
				Status:           store.DocumentStatusPending,
				PipelineStatus:   store.PipelineStatusProcessing,
				PageCount:        0,
				ChunkCount:       0,
				EmbeddingCount:   0,
				Stages: store.DocumentStages{
					Parse: store.TaskStage{
						TaskID:    &taskID,
						Status:    store.TaskStatusQueued,
						Attempts:  0,
						UpdatedAt: &updatedAt,
					},
					Chunk: store.TaskStage{Status: store.TaskStatusPending},
					Embed: store.TaskStage{Status: store.TaskStatusPending},
				},
				CreatedAt: time.Date(2026, 1, 1, 0, 0, 0, 0, time.UTC),
				UpdatedAt: time.Date(2026, 1, 2, 0, 0, 0, 0, time.UTC),
			}, nil
		},
	}
	handler := NewHandler(repo, &fakeStorage{}, nil)
	req := newDocumentsRequest(t, http.MethodPost, "/documents/"+docID.String()+"/retry", testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	body := response.Body.String()
	require.Contains(t, body, `"id":"88888888-8888-8888-8888-888888888888"`)
	require.Contains(t, body, `"pipeline_status":"processing"`)
	require.Contains(t, body, `"parse":{`)
	require.Contains(t, body, `"status":"queued"`)
	require.Contains(t, body, `"attempts":0`)
	require.Contains(t, body, `"task_id":"99999999-9999-9999-9999-999999999999"`)
	require.NotContains(t, body, `"storage_path"`)
}

func TestDeleteDocumentLogsSanitizedStructuredErrorWithoutStoragePath(t *testing.T) {
	docID := uuid.MustParse("55555555-5555-5555-5555-555555555555")
	secretPath := "/var/lib/rag/uploads/99999999-secret.pdf"
	var logBuf bytes.Buffer
	logger := slog.New(slog.NewJSONHandler(&logBuf, nil))
	repo := &fakeDocumentRepository{
		deleteTerminalDocument: func(_ context.Context, _, _ uuid.UUID) (string, error) {
			return secretPath, nil
		},
	}
	fileStorage := &fakeStorage{
		deleteErr: &os.PathError{Op: "remove", Path: secretPath, Err: os.ErrPermission},
	}

	handler := NewHandler(repo, fileStorage, logger)
	req := newDocumentsRequest(t, http.MethodDelete, "/documents/"+docID.String(), testTenantID)
	req = req.WithContext(observability.WithRequestID(req.Context(), "req-del-1"))
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusNoContent, response.Code)
	require.NotContains(t, logBuf.String(), "/var/lib/rag/uploads")
	require.NotContains(t, logBuf.String(), "99999999-secret.pdf")

	var entry map[string]any
	require.NoError(t, json.Unmarshal(logBuf.Bytes(), &entry))
	require.Equal(t, "document_file_delete_failed", entry["msg"])
	require.Equal(t, "req-del-1", entry["request_id"])
	require.Equal(t, testTenantID.String(), entry["tenant_id"])
	require.Equal(t, docID.String(), entry["document_id"])
	require.NotEmpty(t, entry["error"])
}

func TestDocumentRoutesRejectMissingTenantAndInvalidID(t *testing.T) {
	handler := NewHandler(&fakeDocumentRepository{}, &fakeStorage{}, nil)
	routes := []struct {
		name   string
		method string
		target string
		body   string
	}{
		{name: "get", method: http.MethodGet, target: "/documents/not-a-uuid"},
		{name: "patch", method: http.MethodPatch, target: "/documents/not-a-uuid", body: `{"metadata":{"a":"b"}}`},
		{name: "delete", method: http.MethodDelete, target: "/documents/not-a-uuid"},
		{name: "retry", method: http.MethodPost, target: "/documents/not-a-uuid/retry"},
	}

	for _, tc := range routes {
		t.Run(tc.name+" missing tenant", func(t *testing.T) {
			req := newDocumentsRequestWithBody(t, tc.method, tc.target, tc.body, uuid.Nil)
			response := httptest.NewRecorder()
			handler.ServeHTTP(response, req)
			require.Equal(t, http.StatusUnauthorized, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"unauthorized"}`, response.Body.String())
		})

		t.Run(tc.name+" invalid id", func(t *testing.T) {
			req := newDocumentsRequestWithBody(t, tc.method, tc.target, tc.body, testTenantID)
			response := httptest.NewRecorder()
			handler.ServeHTTP(response, req)
			require.Equal(t, http.StatusBadRequest, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
		})
	}
}

func TestNewHandlerAcceptsNilLogger(t *testing.T) {
	var constructor func(store.DocumentRepository, storage.Storage, *slog.Logger) http.Handler = NewHandler
	handler := constructor(&fakeDocumentRepository{}, &fakeStorage{}, nil)
	require.NotNil(t, handler)
}
