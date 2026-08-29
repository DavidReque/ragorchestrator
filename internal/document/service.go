package document

import (
	"context"
	"errors"
	"fmt"
	"io"
	"time"

	"github.com/google/uuid"
	"ragorchestrator/internal/queue"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

const (
	maxUploadBytes        int64 = 25 * 1024 * 1024
	reconciliationTimeout       = 5 * time.Second
)

var (
	ErrInactiveTenant = errors.New("tenant is inactive")
	ErrInvalidPDF     = errors.New("invalid PDF")
	ErrSizeExceeded   = errors.New("PDF exceeds maximum size")
	ErrPersistence    = errors.New("document persistence failed")
	ErrPublication    = errors.New("document publication failed")
)

type UploadResult struct {
	DocumentID  uuid.UUID
	TaskID      uuid.UUID
	StoragePath string
	Status      string
}

type Service struct {
	repo      store.Repository
	storage   storage.Storage
	publisher queue.Publisher
	clock     func() time.Time
}

func NewService(repo store.Repository, fileStorage storage.Storage, publisher queue.Publisher, clock func() time.Time) *Service {
	if clock == nil {
		clock = time.Now
	}
	return &Service{
		repo:      repo,
		storage:   fileStorage,
		publisher: publisher,
		clock:     clock,
	}
}

func (s *Service) Upload(ctx context.Context, tenantID uuid.UUID, src io.Reader, filename, contentType string) (UploadResult, error) {
	active, err := s.repo.TenantIsActive(ctx, tenantID)
	if err != nil {
		return UploadResult{}, fmt.Errorf("%w: check tenant activity: %w", ErrPersistence, err)
	}
	if !active {
		return UploadResult{}, ErrInactiveTenant
	}

	stored, err := s.storage.SavePDF(ctx, src, filename, contentType, maxUploadBytes)
	if err != nil {
		switch {
		case errors.Is(err, storage.ErrInvalidPDF):
			return UploadResult{}, fmt.Errorf("%w: %w", ErrInvalidPDF, err)
		case errors.Is(err, storage.ErrSizeExceeded):
			return UploadResult{}, fmt.Errorf("%w: %w", ErrSizeExceeded, err)
		default:
			return UploadResult{}, fmt.Errorf("save PDF: %w", err)
		}
	}

	cleanup := true
	defer func() {
		if cleanup {
			s.deleteStoredFile(ctx, stored.Path)
		}
	}()

	documentID := uuid.New()
	taskID := uuid.New()
	document := store.Document{
		ID:               documentID,
		TenantID:         tenantID,
		OriginalFilename: filename,
		ContentType:      contentType,
		StoragePath:      stored.Path,
		SizeBytes:        stored.SizeBytes,
		ChecksumSHA256:   stored.ChecksumSHA256,
		Status:           store.DocumentStatusPending,
	}
	task := store.Task{
		ID:         taskID,
		TenantID:   tenantID,
		DocumentID: documentID,
		TaskType:   "document.parse",
		Status:     store.TaskStatusPending,
	}

	if err := s.repo.CreateDocumentAndTask(ctx, document, task); err != nil {
		return UploadResult{}, fmt.Errorf("%w: create document and task: %w", ErrPersistence, err)
	}

	event := queue.ProcessEvent{
		EventType:   "document.process",
		Version:     1,
		TaskID:      task.ID,
		DocumentID:  document.ID,
		TenantID:    tenantID,
		StoragePath: stored.Path,
	}
	if err := s.publisher.PublishDocumentProcess(ctx, event); err != nil {
		s.markFailed(ctx, task.ID, document.ID, truncateFailureMessage(err.Error()))
		return UploadResult{}, fmt.Errorf("%w: publish document process event: %w", ErrPublication, err)
	}

	if err := s.repo.MarkQueued(ctx, task.ID, document.ID, s.clock()); err != nil {
		s.markFailed(ctx, task.ID, document.ID, truncateFailureMessage(err.Error()))
		return UploadResult{}, fmt.Errorf("%w: mark queued: %w", ErrPersistence, err)
	}

	cleanup = false
	return UploadResult{
		DocumentID:  document.ID,
		TaskID:      task.ID,
		StoragePath: stored.Path,
		Status:      store.TaskStatusQueued,
	}, nil
}

func (s *Service) deleteStoredFile(ctx context.Context, path string) {
	cleanupCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), reconciliationTimeout)
	defer cancel()
	_ = s.storage.Delete(cleanupCtx, path)
}

func (s *Service) markFailed(ctx context.Context, taskID, documentID uuid.UUID, message string) {
	reconciliationCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), reconciliationTimeout)
	defer cancel()
	_ = s.repo.MarkFailed(reconciliationCtx, taskID, documentID, message)
}

func truncateFailureMessage(message string) string {
	const maxFailureMessageCodePoints = 1024

	runes := []rune(message)
	if len(runes) > maxFailureMessageCodePoints {
		return string(runes[:maxFailureMessageCodePoints])
	}
	return message
}
