package store

import (
	"context"
	"time"

	"github.com/google/uuid"
)

const (
	DocumentStatusPending    = "pending"
	DocumentStatusProcessing = "processing"
	DocumentStatusCompleted  = "completed"
	DocumentStatusFailed     = "failed"

	TaskStatusPending    = "pending"
	TaskStatusQueued     = "queued"
	TaskStatusProcessing = "processing"
	TaskStatusCompleted  = "completed"
	TaskStatusFailed     = "failed"
)

// Document represents a document stored in the system.
type Document struct {
	ID, TenantID uuid.UUID
	OriginalFilename, ContentType, StoragePath string
	SizeBytes int64 // Size of the document in bytes
	ChecksumSHA256 string // SHA256 checksum of the document content
	Status string
}

type Task struct {
	ID, TenantID, DocumentID uuid.UUID
	TaskType, Status string
	Attempts int
}

type Repository interface {
	TenantIsActive(ctx context.Context, tenantID uuid.UUID) (bool, error)
	CreateDocumentAndTask(ctx context.Context, document Document, task Task) error
	MarkQueued(ctx context.Context, taskID, documentID uuid.UUID, queuedAt time.Time) error
	MarkFailed(ctx context.Context, taskID, documentID uuid.UUID, message string) error
	Ping(ctx context.Context) error
	Close()
}
