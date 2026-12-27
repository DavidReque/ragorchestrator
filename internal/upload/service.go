package upload

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"time"

	"github.com/google/uuid"
	"ragorchestrator/internal/processing"
	"ragorchestrator/internal/storage"
	"ragorchestrator/internal/store"
)

const (
	DefaultMaxUploadBytes int64 = 25 * 1024 * 1024
	reconciliationTimeout       = 5 * time.Second
)

var (
	ErrInactiveTenant       = errors.New("tenant is inactive")
	ErrInvalidFile          = errors.New("invalid file")
	ErrUnsupportedMediaType = errors.New("unsupported media type")
	ErrSizeExceeded         = errors.New("file exceeds maximum size")
	ErrPersistence          = errors.New("document persistence failed")
)

type UploadResult struct {
	DocumentID  uuid.UUID
	TaskID      uuid.UUID
	StoragePath string
	Status      string
}

type Service struct {
	repo           store.Repository
	storage        storage.Storage
	maxUploadBytes int64
}

func NewService(repo store.Repository, fileStorage storage.Storage) *Service {
	return &Service{
		repo:           repo,
		storage:        fileStorage,
		maxUploadBytes: DefaultMaxUploadBytes,
	}
}

func (s *Service) WithMaxUploadBytes(maxBytes int64) *Service {
	if maxBytes > 0 {
		s.maxUploadBytes = maxBytes
	}
	return s
}

func (s *Service) MaxUploadBytes() int64 {
	if s == nil || s.maxUploadBytes <= 0 {
		return DefaultMaxUploadBytes
	}
	return s.maxUploadBytes
}

func (s *Service) Upload(ctx context.Context, tenantID uuid.UUID, src io.Reader, filename, contentType string, docMetadata map[string]any) (UploadResult, error) {
	active, err := s.repo.TenantIsActive(ctx, tenantID)
	if err != nil {
		return UploadResult{}, fmt.Errorf("%w: check tenant activity: %w", ErrPersistence, err)
	}
	if !active {
		return UploadResult{}, ErrInactiveTenant
	}

	stored, err := s.storage.SaveDocument(ctx, src, filename, contentType, s.MaxUploadBytes())
	if err != nil {
		switch {
		case errors.Is(err, storage.ErrInvalidFile):
			return UploadResult{}, fmt.Errorf("%w: %w", ErrInvalidFile, err)
		case errors.Is(err, storage.ErrUnsupportedMediaType):
			return UploadResult{}, fmt.Errorf("%w: %w", ErrUnsupportedMediaType, err)
		case errors.Is(err, storage.ErrSizeExceeded):
			return UploadResult{}, fmt.Errorf("%w: %w", ErrSizeExceeded, err)
		default:
			return UploadResult{}, fmt.Errorf("save document: %w", err)
		}
	}

	cleanup := true
	defer func() {
		if cleanup {
			s.deleteStoredFile(ctx, stored.Path)
		}
	}()

	verifiedContentType := stored.ContentType
	if verifiedContentType == "" {
		verifiedContentType = contentType
	}
	documentID := uuid.New()
	taskID := uuid.New()
	document := store.Document{
		ID:               documentID,
		TenantID:         tenantID,
		OriginalFilename: filename,
		ContentType:      verifiedContentType,
		StoragePath:      stored.Path,
		SizeBytes:        stored.SizeBytes,
		ChecksumSHA256:   stored.ChecksumSHA256,
		Status:           store.DocumentStatusPending,
		Metadata:         docMetadata,
	}
	task := store.Task{
		ID:         taskID,
		TenantID:   tenantID,
		DocumentID: documentID,
		TaskType:   store.TaskTypeParse,
		Status:     store.TaskStatusQueued,
	}

	event := processing.ProcessEvent{
		EventType:   processing.ProcessEventType,
		Version:     store.EventVersion,
		TaskID:      taskID,
		DocumentID:  documentID,
		TenantID:    tenantID,
		StoragePath: stored.Path,
	}
	payload, err := json.Marshal(event)
	if err != nil {
		return UploadResult{}, fmt.Errorf("%w: marshal outbox event: %w", ErrPersistence, err)
	}

	outboxEvent := store.OutboxEvent{
		ID:        uuid.New(),
		TaskID:    taskID,
		EventType: event.EventType,
		Payload:   payload,
	}
	if err := s.repo.CreateDocumentTaskAndOutbox(ctx, document, task, outboxEvent); err != nil {
		if errors.Is(err, store.ErrDuplicateDocument) {
			return UploadResult{}, err
		}
		return UploadResult{}, fmt.Errorf("%w: create document, task, and outbox event: %w", ErrPersistence, err)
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
