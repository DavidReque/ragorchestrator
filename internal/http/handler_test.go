package http

import (
	"bytes"
	"context"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
	"ragorchestrator/internal/document"
	"ragorchestrator/internal/queue"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

var testTenantID = uuid.MustParse("11111111-1111-1111-1111-111111111111")

type serviceRepository struct {
	active          bool
	tenantErr       error
	createErr       error
	queuedErr       error
	failedErr       error
	tenantCalls     int
	createdDocument store.Document
	createdTask     store.Task
}

var _ store.Repository = (*serviceRepository)(nil)

func (r *serviceRepository) TenantIsActive(context.Context, uuid.UUID) (bool, error) {
	r.tenantCalls++
	return r.active, r.tenantErr
}

func (r *serviceRepository) CreateDocumentAndTask(_ context.Context, doc store.Document, task store.Task) error {
	r.createdDocument = doc
	r.createdTask = task
	return r.createErr
}

func (r *serviceRepository) MarkQueued(context.Context, uuid.UUID, uuid.UUID, time.Time) error {
	return r.queuedErr
}

func (r *serviceRepository) MarkFailed(context.Context, uuid.UUID, uuid.UUID, string) error {
	return r.failedErr
}

func (*serviceRepository) Ping(context.Context) error { return nil }

func (*serviceRepository) Close() {}

type serviceStorage struct {
	stored   storage.StoredFile
	saveErr  error
	saveCall int
}

var _ storage.Storage = (*serviceStorage)(nil)

func (s *serviceStorage) SavePDF(_ context.Context, _ io.Reader, _, _ string, _ int64) (storage.StoredFile, error) {
	s.saveCall++
	if s.saveErr != nil {
		return storage.StoredFile{}, s.saveErr
	}
	return s.stored, nil
}

func (*serviceStorage) Delete(context.Context, string) error { return nil }

type servicePublisher struct {
	publishErr  error
	publishCall int
}

var _ queue.Publisher = (*servicePublisher)(nil)

func (p *servicePublisher) PublishDocumentProcess(context.Context, queue.ProcessEvent) error {
	p.publishCall++
	return p.publishErr
}

func (*servicePublisher) Ping(context.Context) error { return nil }

type healthRepository struct {
	pingErr   error
	pingCalls int
}

func (r *healthRepository) Ping(context.Context) error {
	r.pingCalls++
	return r.pingErr
}

type healthPublisher struct {
	pingErr   error
	pingCalls int
}

func (p *healthPublisher) Ping(context.Context) error {
	p.pingCalls++
	return p.pingErr
}

func successfulHandlerService() (*document.Service, *serviceRepository) {
	repo := &serviceRepository{active: true}
	fileStorage := &serviceStorage{stored: storage.StoredFile{
		Path:           "/uploads/file.pdf",
		SizeBytes:      13,
		ChecksumSHA256: "checksum",
	}}
	publisher := &servicePublisher{}
	return document.NewService(repo, fileStorage, publisher, time.Now), repo
}

func handlerServiceWithErrors() (*document.Service, *serviceRepository, *serviceStorage, *servicePublisher) {
	repo := &serviceRepository{active: true}
	fileStorage := &serviceStorage{stored: storage.StoredFile{Path: "/uploads/file.pdf"}}
	publisher := &servicePublisher{}
	return document.NewService(repo, fileStorage, publisher, time.Now), repo, fileStorage, publisher
}

func healthyRepo() *healthRepository { return &healthRepository{} }

func healthyPublisher() *healthPublisher { return &healthPublisher{} }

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

func newUploadRequest(t *testing.T, body io.Reader, contentType, tenant string) *http.Request {
	t.Helper()
	req := httptest.NewRequest(http.MethodPost, "/upload", body)
	req.Header.Set("Content-Type", contentType)
	if tenant != "" {
		req.Header.Set("X-Tenant-ID", tenant)
	}
	return req
}

func requireJSONResponse(t *testing.T, response *httptest.ResponseRecorder) {
	t.Helper()
	require.True(t, strings.HasPrefix(response.Header().Get("Content-Type"), "application/json"))
}

func TestUploadReturnsCreatedIDs(t *testing.T) {
	service, repo := successfulHandlerService()
	repoHealth := healthyRepo()
	publisherHealth := healthyPublisher()
	handler := NewHandler(service, repoHealth, publisherHealth)
	body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
	req := newUploadRequest(t, body, contentType, testTenantID.String())
	response := httptest.NewRecorder()

	handler.ServeHTTP(response, req)

	require.Equal(t, http.StatusCreated, response.Code)
	require.JSONEq(t, `{"document_id":"`+repo.createdDocument.ID.String()+`","task_id":"`+repo.createdTask.ID.String()+`","status":"queued"}`, response.Body.String())
	require.Equal(t, "application/json", response.Header().Get("Content-Type"))
}

func TestUploadRejectsInvalidRequests(t *testing.T) {
	tests := []struct {
		name   string
		tenant string
		body   func(*testing.T) (io.Reader, string)
	}{
		{
			name:   "missing tenant",
			tenant: "",
			body: func(t *testing.T) (io.Reader, string) {
				return multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
			},
		},
		{
			name:   "malformed tenant",
			tenant: "not-a-uuid",
			body: func(t *testing.T) (io.Reader, string) {
				return multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
			},
		},
		{
			name:   "missing file",
			tenant: testTenantID.String(),
			body: func(t *testing.T) (io.Reader, string) {
				return multipartValueBody(t, "other", "value")
			},
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			service, repo := successfulHandlerService()
			body, contentType := test.body(t)
			req := newUploadRequest(t, body, contentType, test.tenant)
			response := httptest.NewRecorder()

			NewHandler(service, healthyRepo(), healthyPublisher()).ServeHTTP(response, req)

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
		configure  func(*serviceRepository, *serviceStorage, *servicePublisher)
		wantStatus int
		wantError  string
	}{
		{
			name: "invalid PDF",
			configure: func(_ *serviceRepository, fileStorage *serviceStorage, _ *servicePublisher) {
				fileStorage.saveErr = fmt.Errorf("%w: signature", storage.ErrInvalidPDF)
			},
			wantStatus: http.StatusBadRequest,
			wantError:  "invalid_pdf",
		},
		{
			name: "size exceeded",
			configure: func(_ *serviceRepository, fileStorage *serviceStorage, _ *servicePublisher) {
				fileStorage.saveErr = fmt.Errorf("%w: limit", storage.ErrSizeExceeded)
			},
			wantStatus: http.StatusRequestEntityTooLarge,
			wantError:  "size_exceeded",
		},
		{
			name: "inactive tenant",
			configure: func(repo *serviceRepository, _ *serviceStorage, _ *servicePublisher) {
				repo.active = false
			},
			wantStatus: http.StatusNotFound,
			wantError:  "tenant_inactive",
		},
		{
			name: "dependency error",
			configure: func(repo *serviceRepository, _ *serviceStorage, _ *servicePublisher) {
				repo.tenantErr = errors.New("database down")
			},
			wantStatus: http.StatusServiceUnavailable,
			wantError:  "service_unavailable",
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			service, repo, fileStorage, publisher := handlerServiceWithErrors()
			test.configure(repo, fileStorage, publisher)
			body, contentType := multipartBody(t, "file", "report.pdf", "%PDF-1.7\nbody")
			req := newUploadRequest(t, body, contentType, testTenantID.String())
			response := httptest.NewRecorder()

			NewHandler(service, healthyRepo(), healthyPublisher()).ServeHTTP(response, req)

			require.Equal(t, test.wantStatus, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"`+test.wantError+`"}`, response.Body.String())
		})
	}
}

func TestHealthDoesNotCheckDependencies(t *testing.T) {
	repo := healthyRepo()
	publisher := healthyPublisher()
	service, _ := successfulHandlerService()
	request := httptest.NewRequest(http.MethodGet, "/healthz", nil)
	response := httptest.NewRecorder()

	NewHandler(service, repo, publisher).ServeHTTP(response, request)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"status":"ok"}`, response.Body.String())
	require.Zero(t, repo.pingCalls)
	require.Zero(t, publisher.pingCalls)
}

func TestReadinessRequiresBothDependencies(t *testing.T) {
	repo := healthyRepo()
	publisher := healthyPublisher()
	service, _ := successfulHandlerService()
	request := httptest.NewRequest(http.MethodGet, "/readyz", nil)
	response := httptest.NewRecorder()

	NewHandler(service, repo, publisher).ServeHTTP(response, request)

	require.Equal(t, http.StatusOK, response.Code)
	requireJSONResponse(t, response)
	require.JSONEq(t, `{"status":"ready"}`, response.Body.String())
	require.Equal(t, 1, repo.pingCalls)
	require.Equal(t, 1, publisher.pingCalls)
}

func TestReadinessReturnsNotReadyWhenDependencyFails(t *testing.T) {
	tests := []struct {
		name          string
		repoErr       error
		publisherErr  error
		wantRepoCalls int
	}{
		{name: "repository", repoErr: errors.New("database down"), wantRepoCalls: 1},
		{name: "publisher", publisherErr: errors.New("broker down"), wantRepoCalls: 1},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			repo := &healthRepository{pingErr: test.repoErr}
			publisher := &healthPublisher{pingErr: test.publisherErr}
			service, _ := successfulHandlerService()
			request := httptest.NewRequest(http.MethodGet, "/readyz", nil)
			response := httptest.NewRecorder()

			NewHandler(service, repo, publisher).ServeHTTP(response, request)

			require.Equal(t, http.StatusServiceUnavailable, response.Code)
			requireJSONResponse(t, response)
			require.JSONEq(t, `{"error":"not_ready"}`, response.Body.String())
			require.Equal(t, test.wantRepoCalls, repo.pingCalls)
		})
	}
}
