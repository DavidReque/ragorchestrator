package store

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
)

var (
	ErrInvalidAPIKey  = errors.New("invalid api key")
	ErrInactiveTenant = errors.New("inactive tenant")
	ErrTenantConflict = errors.New("tenant slug conflict")
	ErrTenantNotFound = errors.New("tenant not found")
	ErrAPIKeyNotFound = errors.New("api key not found")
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

type Tenant struct {
	ID        uuid.UUID
	Name      string
	Slug      string
	IsActive  bool
	CreatedAt time.Time
}

type TenantAPIKey struct {
	ID        uuid.UUID
	TenantID  uuid.UUID
	Name      string
	KeyPrefix string
	KeyHash   string
	CreatedAt time.Time
	RevokedAt *time.Time
}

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

type TenantAuthenticator interface {
	AuthenticateTenantKey(ctx context.Context, keyHash string) (Tenant, error)
}

type TenantAdminRepository interface {
	CreateTenant(ctx context.Context, name, slug string) (Tenant, error)
	SetTenantActive(ctx context.Context, tenantID uuid.UUID, isActive bool) (Tenant, error)
	CreateTenantAPIKey(ctx context.Context, tenantID uuid.UUID, name, keyPrefix, keyHash string) (TenantAPIKey, error)
	RevokeTenantAPIKey(ctx context.Context, tenantID, keyID uuid.UUID) error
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
