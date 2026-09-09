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
	ID, TenantID                               uuid.UUID
	OriginalFilename, ContentType, StoragePath string
	SizeBytes                                  int64  // Size of the document in bytes
	ChecksumSHA256                             string // SHA256 checksum of the document content
	Status                                     string
}

type Task struct {
	ID, TenantID, DocumentID uuid.UUID
	TaskType, Status         string
	Attempts                 int
}

type OutboxEvent struct {
	ID        uuid.UUID
	TaskID    uuid.UUID
	EventType string
	Payload   []byte
}

type OutboxMessage struct {
	ID        uuid.UUID
	TaskID    uuid.UUID
	EventType string
	Payload   []byte
	Attempts  int
}

type Repository interface {
	TenantIsActive(ctx context.Context, tenantID uuid.UUID) (bool, error)
	CreateDocumentTaskAndOutbox(ctx context.Context, document Document, task Task, event OutboxEvent) error
	Ping(ctx context.Context) error
	Close()
}

type OutboxRepository interface {
	ClaimOutboxEvents(ctx context.Context, now time.Time, lease time.Duration, limit int) ([]OutboxMessage, error)
	MarkOutboxPublished(ctx context.Context, eventID uuid.UUID, publishedAt time.Time) error
	RescheduleOutboxEvent(ctx context.Context, eventID uuid.UUID, availableAt time.Time, lastError string) error
}
