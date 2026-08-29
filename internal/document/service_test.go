package document

import (
	"context"
	"errors"
	"fmt"
	"io"
	"strings"
	"testing"
	"time"

	"ragorchestrator/internal/queue"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

type fakeRepository struct {
	active            bool
	tenantErr         error
	createErr         error
	queuedErr         error
	failedErr         error
	Created           bool
	Document          store.Document
	Task              store.Task
	MarkQueuedCalled  bool
	QueuedTaskID      uuid.UUID
	QueuedDocumentID  uuid.UUID
	QueuedAt          time.Time
	MarkFailedCalled  bool
	FailedTaskID      uuid.UUID
	FailedDocumentID  uuid.UUID
	FailedMessage     string
	FailedContextErr  error
	FailedHasDeadline bool
	calls             *[]string
}

var _ store.Repository = (*fakeRepository)(nil)

func (f *fakeRepository) TenantIsActive(context.Context, uuid.UUID) (bool, error) {
	*f.calls = append(*f.calls, "tenant-active")
	return f.active, f.tenantErr
}

func (f *fakeRepository) CreateDocumentAndTask(_ context.Context, document store.Document, task store.Task) error {
	*f.calls = append(*f.calls, "create")
	f.Created = true
	f.Document = document
	f.Task = task
	return f.createErr
}

func (f *fakeRepository) MarkQueued(_ context.Context, taskID, documentID uuid.UUID, queuedAt time.Time) error {
	*f.calls = append(*f.calls, "mark-queued")
	f.MarkQueuedCalled = true
	f.QueuedTaskID = taskID
	f.QueuedDocumentID = documentID
	f.QueuedAt = queuedAt
	return f.queuedErr
}

func (f *fakeRepository) MarkFailed(ctx context.Context, taskID, documentID uuid.UUID, message string) error {
	*f.calls = append(*f.calls, "mark-failed")
	f.MarkFailedCalled = true
	f.FailedTaskID = taskID
	f.FailedDocumentID = documentID
	f.FailedMessage = message
	f.FailedContextErr = ctx.Err()
	_, f.FailedHasDeadline = ctx.Deadline()
	return f.failedErr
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

func (f *fakeStorage) SavePDF(_ context.Context, _ io.Reader, originalFilename, contentType string, maxBytes int64) (storage.StoredFile, error) {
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

type fakePublisher struct {
	event  queue.ProcessEvent
	err    error
	Called bool
	calls  *[]string
}

var _ queue.Publisher = (*fakePublisher)(nil)

func (f *fakePublisher) PublishDocumentProcess(_ context.Context, event queue.ProcessEvent) error {
	*f.calls = append(*f.calls, "publish")
	f.Called = true
	f.event = event
	return f.err
}

// Ping is a no-op for the fake publisher.
func (*fakePublisher) Ping(context.Context) error { return nil }

func newSuccessfulFakes() (*fakeRepository, *fakeStorage, *fakePublisher) {
	calls := []string{}
	repo := &fakeRepository{active: true, calls: &calls}
	fileStorage := &fakeStorage{
		stored: storage.StoredFile{
			Path:           "/uploads/file.pdf",
			SizeBytes:      13,
			ChecksumSHA256: "checksum",
		},
		calls: &calls,
	}
	publisher := &fakePublisher{calls: &calls}
	return repo, fileStorage, publisher
}

func upload(t *testing.T, service *Service, tenantID uuid.UUID) (UploadResult, error) {
	t.Helper()
	return service.Upload(context.Background(), tenantID, strings.NewReader("%PDF-1.7\nbody"), "report.pdf", "application/pdf")
}

func TestUploadPublishesAfterDatabaseCommit(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	service := NewService(repo, fileStorage, publisher, func() time.Time { return time.Unix(100, 0).UTC() })
	tenantID := uuid.New()

	result, err := upload(t, service, tenantID)
	require.NoError(t, err)
	require.Equal(t, "queued", result.Status)
	require.Equal(t, repo.Document.ID, result.DocumentID)
	require.Equal(t, repo.Task.ID, result.TaskID)
	require.Equal(t, repo.Document.StoragePath, result.StoragePath)
	require.Equal(t, fileStorage.stored.Path, result.StoragePath)
	require.True(t, repo.Created)
	require.True(t, publisher.Called)
	require.NotEqual(t, uuid.Nil, repo.Document.ID)
	require.NotEqual(t, uuid.Nil, repo.Task.ID)
	require.Equal(t, repo.Task.ID, publisher.event.TaskID)
	require.Equal(t, repo.Document.ID, publisher.event.DocumentID)
	require.Equal(t, tenantID, publisher.event.TenantID)
	require.Equal(t, "document.process", publisher.event.EventType)
	require.Equal(t, 1, publisher.event.Version)
	require.Equal(t, "/uploads/file.pdf", publisher.event.StoragePath)
	require.True(t, repo.MarkQueuedCalled)
	require.Equal(t, repo.Task.ID, repo.QueuedTaskID)
	require.Equal(t, repo.Document.ID, repo.QueuedDocumentID)
	require.Equal(t, time.Unix(100, 0).UTC(), repo.QueuedAt)
	require.Equal(t, "report.pdf", fileStorage.SaveFilename)
	require.Equal(t, "application/pdf", fileStorage.SaveContentType)
	require.Equal(t, int64(25*1024*1024), fileStorage.SaveLimit)
	require.Equal(t, tenantID, repo.Document.TenantID)
	require.Equal(t, "report.pdf", repo.Document.OriginalFilename)
	require.Equal(t, "application/pdf", repo.Document.ContentType)
	require.Equal(t, "/uploads/file.pdf", repo.Document.StoragePath)
	require.Equal(t, int64(13), repo.Document.SizeBytes)
	require.Equal(t, "checksum", repo.Document.ChecksumSHA256)
	require.Equal(t, store.DocumentStatusPending, repo.Document.Status)
	require.Equal(t, tenantID, repo.Task.TenantID)
	require.Equal(t, repo.Document.ID, repo.Task.DocumentID)
	require.Equal(t, store.TaskStatusPending, repo.Task.Status)
	require.Equal(t, "document.parse", repo.Task.TaskType)
	require.Zero(t, repo.Task.Attempts)
	require.Equal(t, []string{"tenant-active", "save", "create", "publish", "mark-queued"}, *repo.calls)
}

func TestUploadRejectsInactiveTenantBeforeStorage(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	repo.active = false
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrInactiveTenant)
	require.False(t, fileStorage.SaveCalled)
	require.False(t, repo.Created)
	require.False(t, publisher.Called)
	require.Equal(t, []string{"tenant-active"}, *repo.calls)
}

func TestUploadWrapsInvalidPDFError(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New("signature check failed")
	fileStorage.saveErr = fmt.Errorf("%w: %w", storage.ErrInvalidPDF, cause)
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrInvalidPDF)
	require.ErrorIs(t, err, cause)
	require.False(t, repo.Created)
	require.False(t, publisher.Called)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadWrapsSizeExceededError(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New("byte limit reached")
	fileStorage.saveErr = fmt.Errorf("%w: %w", storage.ErrSizeExceeded, cause)
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrSizeExceeded)
	require.ErrorIs(t, err, cause)
	require.False(t, repo.Created)
	require.False(t, publisher.Called)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadWrapsTenantLookupErrorAsPersistence(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New("tenant database unavailable")
	repo.tenantErr = cause
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPersistence)
	require.ErrorIs(t, err, cause)
	require.False(t, fileStorage.SaveCalled)
	require.False(t, repo.Created)
	require.False(t, publisher.Called)
	require.Equal(t, []string{"tenant-active"}, *repo.calls)
}

func TestUploadWrapsStorageFailureWithSaveContext(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New("disk unavailable")
	fileStorage.saveErr = cause
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorContains(t, err, "save PDF")
	require.ErrorIs(t, err, cause)
	require.NotErrorIs(t, err, ErrPersistence)
	require.False(t, repo.Created)
	require.False(t, publisher.Called)
	require.Equal(t, []string{"tenant-active", "save"}, *repo.calls)
}

func TestUploadDeletesStoredFileWhenCreationFails(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New("insert failed")
	repo.createErr = cause
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPersistence)
	require.ErrorIs(t, err, cause)
	require.True(t, fileStorage.DeleteCalled)
	require.Equal(t, "/uploads/file.pdf", fileStorage.DeletedPath)
	require.False(t, publisher.Called)
	require.Equal(t, []string{"tenant-active", "save", "create", "delete"}, *repo.calls)
}

func TestUploadDeletesFileAndMarksFailedWhenPublicationFails(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New("queue unavailable")
	publisher.err = cause
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPublication)
	require.ErrorIs(t, err, cause)
	require.True(t, repo.MarkFailedCalled)
	require.Equal(t, repo.Task.ID, repo.FailedTaskID)
	require.Equal(t, repo.Document.ID, repo.FailedDocumentID)
	require.Equal(t, cause.Error(), repo.FailedMessage)
	require.True(t, fileStorage.DeleteCalled)
	require.Equal(t, "/uploads/file.pdf", fileStorage.DeletedPath)
	require.Equal(t, []string{"tenant-active", "save", "create", "publish", "mark-failed", "delete"}, *repo.calls)
}

func TestUploadKeepsPublicationErrorWhenMarkFailedFails(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	publishCause := errors.New("queue unavailable")
	markFailedCause := errors.New("status update failed")
	publisher.err = publishCause
	repo.failedErr = markFailedCause
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPublication)
	require.ErrorIs(t, err, publishCause)
	require.NotErrorIs(t, err, markFailedCause)
	require.True(t, repo.MarkFailedCalled)
	require.True(t, fileStorage.DeleteCalled)
}

func TestUploadDeletesFileAndMarksFailedWhenQueueTransitionFails(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	cause := errors.New(strings.Repeat("q", 2048))
	repo.queuedErr = cause
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPersistence)
	require.ErrorIs(t, err, cause)
	require.True(t, publisher.Called)
	require.True(t, repo.MarkFailedCalled)
	require.Equal(t, repo.Task.ID, repo.FailedTaskID)
	require.Equal(t, repo.Document.ID, repo.FailedDocumentID)
	require.Equal(t, strings.Repeat("q", 1024), repo.FailedMessage)
	require.True(t, fileStorage.DeleteCalled)
	require.Equal(t, "/uploads/file.pdf", fileStorage.DeletedPath)
	require.Equal(t, []string{"tenant-active", "save", "create", "publish", "mark-queued", "mark-failed", "delete"}, *repo.calls)
}

func TestUploadReconcilesAfterRequestCancellation(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	primaryCause := errors.New("queue unavailable")
	markFailedCause := errors.New("status update unavailable")
	deleteCause := errors.New("delete unavailable")
	publisher.err = primaryCause
	repo.failedErr = markFailedCause
	fileStorage.deleteErr = deleteCause

	ctx, cancel := context.WithCancel(context.Background())
	fileStorage.afterSave = cancel
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := service.Upload(ctx, uuid.New(), strings.NewReader("%PDF-1.7\nbody"), "report.pdf", "application/pdf")
	require.ErrorIs(t, err, ErrPublication)
	require.ErrorIs(t, err, primaryCause)
	require.NotErrorIs(t, err, markFailedCause)
	require.NotErrorIs(t, err, deleteCause)
	require.True(t, repo.MarkFailedCalled)
	require.NoError(t, repo.FailedContextErr)
	require.True(t, repo.FailedHasDeadline)
	require.True(t, fileStorage.DeleteCalled)
	require.NoError(t, fileStorage.DeleteContextErr)
	require.True(t, fileStorage.DeleteHasDeadline)
}

func TestUploadBoundsFailureMessageTo1024UnicodeCodePoints(t *testing.T) {
	repo, fileStorage, publisher := newSuccessfulFakes()
	publisher.err = errors.New(strings.Repeat("界", 2048))
	service := NewService(repo, fileStorage, publisher, time.Now)

	_, err := upload(t, service, uuid.New())
	require.ErrorIs(t, err, ErrPublication)
	require.LessOrEqual(t, len([]rune(repo.FailedMessage)), 1024)
	require.Equal(t, strings.Repeat("界", 1024), repo.FailedMessage)
}
