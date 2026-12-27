package upload

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

var testTenantID = uuid.MustParse("11111111-1111-1111-1111-111111111111")

type serviceRepository struct {
	active          bool
	tenantErr       error
	createErr       error
	tenantCalls     int
	createdDocument store.Document
	createdTask     store.Task
	outboxEvent     store.OutboxEvent
}

var _ store.Repository = (*serviceRepository)(nil)

func (r *serviceRepository) TenantIsActive(context.Context, uuid.UUID) (bool, error) {
	r.tenantCalls++
	return r.active, r.tenantErr
}

func (r *serviceRepository) CreateDocumentTaskAndOutbox(_ context.Context, doc store.Document, task store.Task, event store.OutboxEvent) error {
	r.createdDocument = doc
	r.createdTask = task
	r.outboxEvent = event
	return r.createErr
}

func (*serviceRepository) Ping(context.Context) error { return nil }

func (*serviceRepository) Close() {}

type serviceStorage struct {
	stored   storage.StoredFile
	saveErr  error
	saveCall int
}

var _ storage.Storage = (*serviceStorage)(nil)

func (s *serviceStorage) SaveDocument(_ context.Context, _ io.Reader, _, _ string, _ int64) (storage.StoredFile, error) {
	s.saveCall++
	if s.saveErr != nil {
		return storage.StoredFile{}, s.saveErr
	}
	return s.stored, nil
}

func (*serviceStorage) Delete(context.Context, string) error { return nil }

func successfulHandlerService() (*Service, *serviceRepository) {
	repo := &serviceRepository{active: true}
	fileStorage := &serviceStorage{stored: storage.StoredFile{
		Path:           "/uploads/file.pdf",
		SizeBytes:      13,
		ChecksumSHA256: "checksum",
		ContentType:    storage.MIMEApplicationPDF,
	}}
	return NewService(repo, fileStorage), repo
}

func handlerServiceWithErrors() (*Service, *serviceRepository, *serviceStorage) {
	repo := &serviceRepository{active: true}
	fileStorage := &serviceStorage{stored: storage.StoredFile{
		Path:        "/uploads/file.pdf",
		ContentType: storage.MIMEApplicationPDF,
	}}
	return NewService(repo, fileStorage), repo, fileStorage
}

func multipartBody(t *testing.T, field, filename, content string) (io.Reader, string) {
	t.Helper()
	var body bytes.Buffer
	writer := multipart.NewWriter(&body)
	part, err := writer.CreateFormFile(field, filename)
	require.NoError(t, err)
	_, err = io.WriteString(part, content)
	require.NoError(t, err)
	require.NoError(t, writer.Close())
	return &body, writer.FormDataContentType()
}

func multipartValueBody(t *testing.T, field, value string) (io.Reader, string) {
	t.Helper()
	var body bytes.Buffer
	writer := multipart.NewWriter(&body)
	require.NoError(t, writer.WriteField(field, value))
	require.NoError(t, writer.Close())
	return &body, writer.FormDataContentType()
}

func multipartBodyWithMetadata(t *testing.T, filename, content string, metadataValues ...string) (io.Reader, string) {
	t.Helper()
	var body bytes.Buffer
	writer := multipart.NewWriter(&body)
	part, err := writer.CreateFormFile("file", filename)
	require.NoError(t, err)
	_, err = io.WriteString(part, content)
	require.NoError(t, err)
	for _, val := range metadataValues {
		require.NoError(t, writer.WriteField("metadata", val))
	}
	require.NoError(t, writer.Close())
	return &body, writer.FormDataContentType()
}

func newUploadRequest(t *testing.T, body io.Reader, contentType string, tenantID uuid.UUID) *http.Request {
	t.Helper()
	req := httptest.NewRequest(http.MethodPost, "/upload", body)
	req.Header.Set("Content-Type", contentType)
	if tenantID != uuid.Nil {
		req = req.WithContext(auth.WithTenantID(req.Context(), tenantID))
	}
	return req
}

func requireJSONResponse(t *testing.T, response *httptest.ResponseRecorder) {
	t.Helper()
	require.True(t, strings.HasPrefix(response.Header().Get("Content-Type"), "application/json"))
}

func TestUploadReturnsCreatedIDs(t *testing.T) {
	service, repo := successfulHandlerService()
	handler := NewHandler(service)
	body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
	req := newUploadRequest(t, body, contentType, testTenantID)
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusCreated, response.Code)
	require.JSONEq(t, `{"document_id":"`+repo.createdDocument.ID.String()+`","task_id":"`+repo.createdTask.ID.String()+`","status":"queued"}`, response.Body.String())
	require.Equal(t, "application/json", response.Header().Get("Content-Type"))
}

func TestUploadRejectsUnauthenticatedContext(t *testing.T) {
	service, repo := successfulHandlerService()
	body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
	req := newUploadRequest(t, body, contentType, uuid.Nil)
	response := httptest.NewRecorder()

	NewHandler(service).ServeHTTP(response, req)

	require.Equal(t, http.StatusUnauthorized, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"unauthorized"}`, response.Body.String())
	require.Zero(t, repo.tenantCalls)
}

func TestUploadRejectsInvalidRequests(t *testing.T) {
	tests := []struct {
		name string
		body func(*testing.T) (io.Reader, string)
	}{
		{
			name: "missing file",
			body: func(t *testing.T) (io.Reader, string) {
				return multipartValueBody(t, "other", "value")
			},
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			service, repo := successfulHandlerService()
			body, contentType := test.body(t)
			req := newUploadRequest(t, body, contentType, testTenantID)
			response := httptest.NewRecorder()

			NewHandler(service).ServeHTTP(response, req)

			require.Equal(t, http.StatusBadRequest, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
			require.Zero(t, repo.tenantCalls)
		})
	}
}

func TestUploadMapsServiceErrors(t *testing.T) {
	tests := []struct {
		name       string
		configure  func(*serviceRepository, *serviceStorage)
		wantStatus int
		wantError  string
	}{
		{
			name: "invalid file",
			configure: func(_ *serviceRepository, fileStorage *serviceStorage) {
				fileStorage.saveErr = fmt.Errorf("%w: signature", storage.ErrInvalidFile)
			},
			wantStatus: http.StatusBadRequest,
			wantError:  "invalid_file",
		},
		{
			name: "unsupported media type",
			configure: func(_ *serviceRepository, fileStorage *serviceStorage) {
				fileStorage.saveErr = fmt.Errorf("%w: png", storage.ErrUnsupportedMediaType)
			},
			wantStatus: http.StatusUnsupportedMediaType,
			wantError:  "unsupported_media_type",
		},
		{
			name: "size exceeded",
			configure: func(_ *serviceRepository, fileStorage *serviceStorage) {
				fileStorage.saveErr = fmt.Errorf("%w: limit", storage.ErrSizeExceeded)
			},
			wantStatus: http.StatusRequestEntityTooLarge,
			wantError:  "size_exceeded",
		},
		{
			name: "inactive tenant",
			configure: func(repo *serviceRepository, _ *serviceStorage) {
				repo.active = false
			},
			wantStatus: http.StatusNotFound,
			wantError:  "tenant_inactive",
		},
		{
			name: "dependency error",
			configure: func(repo *serviceRepository, _ *serviceStorage) {
				repo.tenantErr = errors.New("database down")
			},
			wantStatus: http.StatusServiceUnavailable,
			wantError:  "service_unavailable",
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			service, repo, fileStorage := handlerServiceWithErrors()
			test.configure(repo, fileStorage)
			body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
			req := newUploadRequest(t, body, contentType, testTenantID)
			response := httptest.NewRecorder()

			NewHandler(service).ServeHTTP(response, req)

			require.Equal(t, test.wantStatus, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"`+test.wantError+`"}`, response.Body.String())
		})
	}
}

func TestUploadReturnsConflictWithExistingDocumentIDOnDuplicate(t *testing.T) {
	service, repo, _ := handlerServiceWithErrors()
	existingID := uuid.MustParse("22222222-2222-2222-2222-222222222222")
	repo.createErr = &store.DuplicateDocumentError{DocumentID: existingID}

	body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
	req := newUploadRequest(t, body, contentType, testTenantID)
	response := httptest.NewRecorder()

	NewHandler(service).ServeHTTP(response, req)

	require.Equal(t, http.StatusConflict, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"duplicate_document","document_id":"22222222-2222-2222-2222-222222222222"}`, response.Body.String())
}

func TestUploadReturnsConflictWithoutDocumentIDWhenMissing(t *testing.T) {
	service, repo, _ := handlerServiceWithErrors()
	repo.createErr = &store.DuplicateDocumentError{}

	body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
	req := newUploadRequest(t, body, contentType, testTenantID)
	response := httptest.NewRecorder()

	NewHandler(service).ServeHTTP(response, req)

	require.Equal(t, http.StatusConflict, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"duplicate_document"}`, response.Body.String())
}

func TestUploadHandlerWithValidMetadata(t *testing.T) {
	service, repo := successfulHandlerService()
	body, contentType := multipartBodyWithMetadata(t, "report.pdf", "%PDF-1.7\nbody", `{"department":"legal","year":2026}`)
	req := newUploadRequest(t, body, contentType, testTenantID)
	response := httptest.NewRecorder()

	NewHandler(service).ServeHTTP(response, req)

	require.Equal(t, http.StatusCreated, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"document_id":"`+repo.createdDocument.ID.String()+`","task_id":"`+repo.createdTask.ID.String()+`","status":"queued"}`, response.Body.String())
	require.Equal(t, map[string]any{
		"department": "legal",
		"year":       float64(2026),
	}, repo.createdDocument.Metadata)
}

func TestUploadHandlerWithEmptyMetadataField(t *testing.T) {
	for _, raw := range []string{"", "   "} {
		service, repo := successfulHandlerService()
		body, contentType := multipartBodyWithMetadata(t, "report.pdf", "%PDF-1.7\nbody", raw)
		req := newUploadRequest(t, body, contentType, testTenantID)
		response := httptest.NewRecorder()

		NewHandler(service).ServeHTTP(response, req)

		require.Equal(t, http.StatusCreated, response.Code)
		require.NotNil(t, repo.createdDocument.Metadata)
		require.Empty(t, repo.createdDocument.Metadata)
	}
}

func TestUploadHandlerWithInvalidMetadataRejectsBeforeSaving(t *testing.T) {
	cases := []struct {
		name           string
		metadataValues []string
	}{
		{name: "invalid JSON", metadataValues: []string{`{bad`}},
		{name: "nested object", metadataValues: []string{`{"nested":{"a":1}}`}},
		{name: "array value", metadataValues: []string{`{"tags":["a"]}`}},
		{name: "non-object JSON", metadataValues: []string{`["a"]`}},
		{name: "multiple metadata fields", metadataValues: []string{`{"a":1}`, `{"b":2}`}},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			service, repo, fileStorage := handlerServiceWithErrors()
			body, contentType := multipartBodyWithMetadata(t, "report.pdf", "%PDF-1.7\nbody", tc.metadataValues...)
			req := newUploadRequest(t, body, contentType, testTenantID)
			response := httptest.NewRecorder()

			NewHandler(service).ServeHTTP(response, req)

			require.Equal(t, http.StatusBadRequest, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"bad_request"}`, response.Body.String())
			require.Zero(t, repo.tenantCalls)
			require.Zero(t, fileStorage.saveCall)
		})
	}
}

func TestUploadHandlerEnforcesServiceMaxUploadBytes(t *testing.T) {
	service, repo, fileStorage := handlerServiceWithErrors()
	service = service.WithMaxUploadBytes(32)
	oversizedContent := "%PDF-1.7\n" + strings.Repeat("a", int(multipartOverhead)+64)
	body, contentType := multipartBody(t, "file", "large.pdf", oversizedContent)
	req := newUploadRequest(t, body, contentType, testTenantID)
	response := httptest.NewRecorder()

	NewHandler(service).ServeHTTP(response, req)

	require.Equal(t, http.StatusRequestEntityTooLarge, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"error":"size_exceeded"}`, response.Body.String())
	require.Zero(t, repo.tenantCalls)
	require.Zero(t, fileStorage.saveCall)
}

func TestUploadHandlerEndToEndMultiformatStorage(t *testing.T) {
	t.Run("accepts valid txt and persists verified mime", func(t *testing.T) {
		uploadDir := t.TempDir()
		repo := &serviceRepository{active: true}
		handler := NewHandler(NewService(repo, storage.NewLocalStorage(uploadDir)))

		body, contentType := multipartBody(t, "file", "notes.txt", "hola multiformat")
		req := newUploadRequest(t, body, contentType, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusCreated, response.Code)
		require.Equal(t, storage.MIMETextPlain, repo.createdDocument.ContentType)
		require.Equal(t, ".txt", filepath.Ext(repo.createdDocument.StoragePath))
		require.FileExists(t, repo.createdDocument.StoragePath)
	})

	t.Run("rejects corrupted pdf with invalid_file", func(t *testing.T) {
		uploadDir := t.TempDir()
		repo := &serviceRepository{active: true}
		handler := NewHandler(NewService(repo, storage.NewLocalStorage(uploadDir)))

		body, contentType := multipartBody(t, "file", "broken.pdf", "not a pdf")
		req := newUploadRequest(t, body, contentType, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusBadRequest, response.Code)
		requireJSONResponse(t, response)
		require.JSONEq(t, `{"error":"invalid_file"}`, response.Body.String())
		entries, err := os.ReadDir(uploadDir)
		require.NoError(t, err)
		require.Empty(t, entries)
	})

	t.Run("rejects unsupported png with unsupported_media_type", func(t *testing.T) {
		uploadDir := t.TempDir()
		repo := &serviceRepository{active: true}
		handler := NewHandler(NewService(repo, storage.NewLocalStorage(uploadDir)))

		body, contentType := multipartBody(t, "file", "image.png", "\x89PNG\r\n\x1a\n\x00\x00")
		req := newUploadRequest(t, body, contentType, testTenantID)
		response := httptest.NewRecorder()

		handler.ServeHTTP(response, req)

		require.Equal(t, http.StatusUnsupportedMediaType, response.Code)
		requireJSONResponse(t, response)
		require.JSONEq(t, `{"error":"unsupported_media_type"}`, response.Body.String())
		entries, err := os.ReadDir(uploadDir)
		require.NoError(t, err)
		require.Empty(t, entries)
	})
}
