package upload

import (
	"context"
	"errors"
	"fmt"
	"io"
	"strings"
	"testing"

	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

type fakeRepository struct {
	active    bool
	tenantErr error
	createErr error
	Created   bool
	Document  store.Document
	Task      store.Task
	Event     store.OutboxEvent
	calls     *[]string
}

var _ store.Repository = (*fakeRepository)(nil)
var _ func(store.Repository, storage.Storage) *Service = NewService

func (f *fakeRepository) TenantIsActive(context.Context, uuid.UUID) (bool, error) {
	*f.calls = append(*f.calls, "tenant-active")
	return f.active, f.tenantErr
}

func (f *fakeRepository) CreateDocumentTaskAndOutbox(_ context.Context, document store.Document, task store.Task, event store.OutboxEvent) error {
	*f.calls = append(*f.calls, "create")
	f.Created = true
	f.Document = document
	f.Task = task
	f.Event = event
	return f.createErr
}

func (*fakeRepository) Ping(context.Context) error { return nil }

func (*fakeRepository) Close() {}

type fakeStorage struct {
	stored            storage.StoredFile
	saveErr           error
	deleteErr         error
	SaveCalled        bool
	SaveLimit         int64
	SaveFilename      string
	SaveContentType   string
	DeleteCalled      bool
	DeletedPath       string
	DeleteContextErr  error
	DeleteHasDeadline bool
	afterSave         func()
	calls             *[]string
}

var _ storage.Storage = (*fakeStorage)(nil)

func (f *fakeStorage) SaveDocument(_ context.Context, _ io.Reader, originalFilename, contentType string, maxBytes int64) (storage.StoredFile, error) {
	*f.calls = append(*f.calls, "save")
	f.SaveCalled = true
	f.SaveLimit = maxBytes
	f.SaveFilename = originalFilename
	f.SaveContentType = contentType
	if f.saveErr != nil {
		return storage.StoredFile{}, f.saveErr
	}
	if f.stored.Path == "" {
		f.stored = storage.StoredFile{
			Path:           "/uploads/file.pdf",
			SizeBytes:      13,
			ChecksumSHA256: "checksum",
			ContentType:    storage.MIMEApplicationPDF,
		}
	}
	if f.afterSave != nil {
		f.afterSave()
	}
	return f.stored, nil
}

func (f *fakeStorage) Delete(ctx context.Context, path string) error {
	*f.calls = append(*f.calls, "delete")
	f.DeleteCalled = true
	f.DeletedPath = path
	f.DeleteContextErr = ctx.Err()
	_, f.DeleteHasDeadline = ctx.Deadline()
	return f.deleteErr
}

func newSuccessfulFakes() (*fakeRepository, *fakeStorage) {
	calls := []string{}
	repo := &fakeRepository{active: true, calls: &calls}
	fileStorage := &fakeStorage{
		stored: storage.StoredFile{
			Path:           "/uploads/file.pdf",
			SizeBytes:      13,
			ChecksumSHA256: "checksum",
			ContentType:    storage.MIMEApplicationPDF,
		},
		calls: &calls,
	}
	return repo, fileStorage
}

func upload(t *testing.T, service *Service, tenantID uuid.UUID) (UploadResult, error) {
	t.Helper()
	return service.Upload(context.Background(), tenantID, strings.NewReader("%PDF-1.7\nbody"), "report.pdf", "application/pdf", nil)
}

func TestUploadPersistsQueuedTaskAndOutbox(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	service := NewService(repo, fileStorage)
	tenantID := uuid.New()

	result, err := upload(t, service, tenantID)
	require.NoError(t, err)
	require.Equal(t, store.TaskStatusQueued, result.Status)
	require.Equal(t, repo.Document.ID, result.DocumentID)
	require.Equal(t, repo.Task.ID, result.TaskID)
	require.Equal(t, repo.Document.StoragePath, result.StoragePath)
	require.Equal(t, fileStorage.stored.Path, result.StoragePath)
	require.True(t, repo.Created)
	require.NotEqual(t, uuid.Nil, repo.Document.ID)
	require.NotEqual(t, uuid.Nil, repo.Task.ID)
	require.Equal(t, store.TaskStatusQueued, repo.Task.Status)
	require.Equal(t, "document.process", repo.Event.EventType)
	require.NotEqual(t, uuid.Nil, repo.Event.ID)
	require.Equal(t, repo.Task.ID, repo.Event.TaskID)
	require.Equal(t, "/uploads/file.pdf", repo.Document.StoragePath)
	require.Equal(t, repo.Event.TaskID, repo.Task.ID)
	expectedPayload := fmt.Sprintf(
		`{"event_type":"document.process","version":1,"task_id":"%s","document_id":"%s","tenant_id":"%s","storage_path":"/uploads/file.pdf"}`,
		repo.Task.ID, repo.Document.ID, tenantID,
	)
	require.Equal(t, expectedPayload, string(repo.Event.Payload))
	require.Equal(t, "report.pdf", fileStorage.SaveFilename)
	require.Equal(t, "application/pdf", fileStorage.SaveContentType)
	require.Equal(t, int64(25*1024*1024), fileStorage.SaveLimit)
	require.Equal(t, tenantID, repo.Document.TenantID)
	require.Equal(t, "report.pdf", repo.Document.OriginalFilename)
	require.Equal(t, "application/pdf", repo.Document.ContentType)
	require.Equal(t, int64(13), repo.Document.SizeBytes)
	require.Equal(t, "checksum", repo.Document.ChecksumSHA256)
	require.Equal(t, store.DocumentStatusPending, repo.Document.Status)
	require.Equal(t, tenantID, repo.Task.TenantID)
	require.Equal(t, repo.Document.ID, repo.Task.DocumentID)
	require.Equal(t, "document.parse", repo.Task.TaskType)
	require.Zero(t, repo.Task.Attempts)
	require.Equal(t, []string{"tenant-active", "save", "create"}, *repo.calls)
}

func TestUploadQueuesWithoutRabbitMQPublisher(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	service := NewService(repo, fileStorage)

	result, err := upload(t, service, uuid.New())

	require.NoError(t, err)
	require.Equal(t, store.TaskStatusQueued, result.Status)
	require.NotEmpty(t, repo.Event.Payload)
}

func TestUploadRejectsInactiveTenantBeforeStorage(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	repo.active = false
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrInactiveTenant)
	require.False(t, fileStorage.SaveCalled)
	require.False(t, repo.Created)
	require.Equal(t, []string{"tenant-active"}, *repo.calls)
}

func TestUploadPersistsVerifiedStorageContentType(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	fileStorage.stored = storage.StoredFile{
		Path:           "/uploads/doc.md",
		SizeBytes:      10,
		ChecksumSHA256: "checksum",
		ContentType:    storage.MIMETextMarkdown,
	}
	service := NewService(repo, fileStorage)

	_, err := service.Upload(context.Background(), uuid.New(), strings.NewReader("# Title\n"), "report.pdf", "application/octet-stream", nil)
	require.NoError(t, err)
	require.Equal(t, "application/octet-stream", fileStorage.SaveContentType)
	require.Equal(t, storage.MIMETextMarkdown, repo.Document.ContentType)
}

func TestUploadWrapsInvalidFileError(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	cause := errors.New("signature check failed")
	fileStorage.saveErr = fmt.Errorf("%w: %w", storage.ErrInvalidFile, cause)
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrInvalidFile)
	require.ErrorIs(t, err, cause)
	require.False(t, repo.Created)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadWrapsUnsupportedMediaTypeError(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	cause := errors.New("unsupported format")
	fileStorage.saveErr = fmt.Errorf("%w: %w", storage.ErrUnsupportedMediaType, cause)
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrUnsupportedMediaType)
	require.ErrorIs(t, err, cause)
	require.False(t, repo.Created)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadWrapsSizeExceededError(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	cause := errors.New("byte limit reached")
	fileStorage.saveErr = fmt.Errorf("%w: %w", storage.ErrSizeExceeded, cause)
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrSizeExceeded)
	require.ErrorIs(t, err, cause)
	require.False(t, repo.Created)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadWrapsTenantLookupErrorAsPersistence(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	cause := errors.New("tenant database unavailable")
	repo.tenantErr = cause
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPersistence)
	require.ErrorIs(t, err, cause)
	require.False(t, fileStorage.SaveCalled)
	require.False(t, repo.Created)
	require.Equal(t, []string{"tenant-active"}, *repo.calls)
}

func TestUploadWrapsStorageFailureWithSaveContext(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	cause := errors.New("disk unavailable")
	fileStorage.saveErr = cause
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorContains(t, err, "save document")
	require.ErrorIs(t, err, cause)
	require.NotErrorIs(t, err, ErrPersistence)
	require.False(t, repo.Created)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadDeletesStoredFileWhenCreationFails(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	cause := errors.New("insert failed")
	repo.createErr = cause
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPersistence)
	require.ErrorIs(t, err, cause)
	require.True(t, fileStorage.DeleteCalled)
	require.Equal(t, "/uploads/file.pdf", fileStorage.DeletedPath)
	require.Equal(t, []string{"tenant-active", "save", "create", "delete"}, *repo.calls)
}

func TestUploadReconcilesFileCleanupAfterRequestCancellation(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	repo.createErr = errors.New("insert failed")
	fileStorage.deleteErr = errors.New("delete unavailable")

	ctx, cancel := context.WithCancel(context.Background())
	fileStorage.afterSave = cancel
	service := NewService(repo, fileStorage)

	_, err := service.Upload(ctx, uuid.New(), strings.NewReader("%PDF-1.7\nbody"), "report.pdf", "application/pdf", nil)
	require.ErrorIs(t, err, ErrPersistence)
	require.True(t, fileStorage.DeleteCalled)
	require.NoError(t, fileStorage.DeleteContextErr)
	require.True(t, fileStorage.DeleteHasDeadline)
}

func TestUploadReturnsDuplicateDocumentAndDeletesStoredFile(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	existingID := uuid.New()
	repo.createErr = &store.DuplicateDocumentError{DocumentID: existingID}
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, store.ErrDuplicateDocument)

	var dupErr *store.DuplicateDocumentError
	require.ErrorAs(t, err, &dupErr)
	require.Equal(t, existingID, dupErr.DocumentID)
	require.True(t, fileStorage.DeleteCalled)
	require.Equal(t, "/uploads/file.pdf", fileStorage.DeletedPath)
	require.Equal(t, []string{"tenant-active", "save", "create", "delete"}, *repo.calls)
}

func TestUploadReturnsDuplicateDocumentWhenExistingIDMissing(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	repo.createErr = &store.DuplicateDocumentError{}
	service := NewService(repo, fileStorage)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, store.ErrDuplicateDocument)

	var dupErr *store.DuplicateDocumentError
	require.ErrorAs(t, err, &dupErr)
	require.Equal(t, uuid.Nil, dupErr.DocumentID)
	require.True(t, fileStorage.DeleteCalled)
}

func TestUploadServiceStoresMetadata(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	service := NewService(repo, fileStorage)
	tenantID := uuid.New()
	docMetadata := map[string]any{
		"department": "legal",
		"year":       2026,
	}

	result, err := service.Upload(context.Background(), tenantID, strings.NewReader("%PDF-1.7\nbody"), "report.pdf", "application/pdf", docMetadata)
	require.NoError(t, err)
	require.Equal(t, store.TaskStatusQueued, result.Status)
	require.Equal(t, docMetadata, repo.Document.Metadata)
}

func TestUploadServiceUsesConfiguredMaxUploadBytes(t *testing.T) {
	repo, fileStorage := newSuccessfulFakes()
	service := NewService(repo, fileStorage).WithMaxUploadBytes(4096)

	_, err := upload(t, service, uuid.New())
	require.NoError(t, err)
	require.True(t, fileStorage.SaveCalled)
	require.Equal(t, int64(4096), fileStorage.SaveLimit)
}
