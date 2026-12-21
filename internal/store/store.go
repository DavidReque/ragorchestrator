package store

import (
	"context"
	"errors"
	"time"

	"github.com/google/uuid"
)

var (
	ErrInvalidAPIKey        = errors.New("invalid api key")
	ErrInactiveTenant       = errors.New("inactive tenant")
	ErrTenantConflict       = errors.New("tenant slug conflict")
	ErrTenantNotFound       = errors.New("tenant not found")
	ErrAPIKeyNotFound       = errors.New("api key not found")
	ErrDocumentNotFound     = errors.New("document not found")
	ErrDocumentProcessing   = errors.New("document is still processing")
	ErrDocumentAlreadyReady = errors.New("document is already ready")
	ErrDuplicateDocument    = errors.New("duplicate document")
)

// DuplicateDocumentError reports that a tenant already has a document with the same checksum.
type DuplicateDocumentError struct {
	DocumentID uuid.UUID
}

func (e *DuplicateDocumentError) Error() string {
	return ErrDuplicateDocument.Error()
}

func (e *DuplicateDocumentError) Unwrap() error {
	return ErrDuplicateDocument
}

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

	TaskTypeParse = "document.parse"
	TaskTypeChunk = "document.chunk"
	TaskTypeEmbed = "document.embed"

	EventTypeProcess = "document.process"
	EventTypeChunk   = "document.chunk"
	EventTypeEmbed   = "document.embed"
	EventVersion     = 1

	PipelineStatusProcessing = "processing"
	PipelineStatusReady      = "ready"
	PipelineStatusFailed     = "failed"

	StaleTaskErrorMessage = "task processing timed out"
	MaxErrorMessageRunes  = 1024
)

// BoundErrorMessage truncates message to at most MaxErrorMessageRunes Unicode code points.
func BoundErrorMessage(message string) string {
	runes := []rune(message)
	if len(runes) <= MaxErrorMessageRunes {
		return message
	}
	return string(runes[:MaxErrorMessageRunes])
}

// ProcessEventPayload is the outbox JSON payload for document.process events.
type ProcessEventPayload struct {
	EventType   string    `json:"event_type"`
	Version     int       `json:"version"`
	TaskID      uuid.UUID `json:"task_id"`
	DocumentID  uuid.UUID `json:"document_id"`
	TenantID    uuid.UUID `json:"tenant_id"`
	StoragePath string    `json:"storage_path"`
}

// TaskEventPayload is the outbox JSON payload for document.chunk and document.embed events.
type TaskEventPayload struct {
	EventType  string    `json:"event_type"`
	Version    int       `json:"version"`
	TaskID     uuid.UUID `json:"task_id"`
	DocumentID uuid.UUID `json:"document_id"`
	TenantID   uuid.UUID `json:"tenant_id"`
}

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
	Metadata                                   map[string]any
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

// TaskStage captures the current state of a single document processing stage.
type TaskStage struct {
	TaskID       *uuid.UUID
	Status       string
	Attempts     int
	ErrorMessage *string
	UpdatedAt    *time.Time
}

// DocumentStages groups the three pipeline stages for a document.
type DocumentStages struct {
	Parse TaskStage
	Chunk TaskStage
	Embed TaskStage
}

// DefaultDocumentStages returns a DocumentStages value with every stage set to pending.
func DefaultDocumentStages() DocumentStages {
	pending := TaskStage{Status: TaskStatusPending}
	return DocumentStages{Parse: pending, Chunk: pending, Embed: pending}
}

// DeriveDocumentPipeline computes the aggregate pipeline status and failure message
// from the document status, optional document-level error, and the three stages.
// Priority:
//  1. Failed: document failed or any stage failed (document error wins, then parse, chunk, embed).
//  2. Ready:  document completed and all three stages completed.
//  3. Processing: everything else.
func DeriveDocumentPipeline(docStatus string, docError *string, stages DocumentStages) (string, *string) {
	if docStatus == DocumentStatusFailed {
		return PipelineStatusFailed, docError
	}

	if stages.Parse.Status == TaskStatusFailed {
		return PipelineStatusFailed, stages.Parse.ErrorMessage
	}
	if stages.Chunk.Status == TaskStatusFailed {
		return PipelineStatusFailed, stages.Chunk.ErrorMessage
	}
	if stages.Embed.Status == TaskStatusFailed {
		return PipelineStatusFailed, stages.Embed.ErrorMessage
	}

	if docStatus == DocumentStatusCompleted &&
		stages.Parse.Status == TaskStatusCompleted &&
		stages.Chunk.Status == TaskStatusCompleted &&
		stages.Embed.Status == TaskStatusCompleted {
		return PipelineStatusReady, nil
	}

	return PipelineStatusProcessing, nil
}

// DocumentSummary is a lightweight projection used by ListDocuments.
type DocumentSummary struct {
	ID               uuid.UUID
	TenantID         uuid.UUID
	OriginalFilename string
	ContentType      string
	Status           string
	PipelineStatus   string
	Metadata         map[string]any
	ErrorMessage     *string
	CreatedAt        time.Time
	UpdatedAt        time.Time
}

// DocumentDetail is the full document projection returned by GetDocument.
type DocumentDetail struct {
	ID               uuid.UUID
	TenantID         uuid.UUID
	OriginalFilename string
	ContentType      string
	SizeBytes        int64
	ChecksumSHA256   string
	StoragePath      string
	Status           string
	PipelineStatus   string
	Metadata         map[string]any
	ErrorMessage     *string
	ParserVersion    *string
	PageCount        int
	ChunkCount       int
	EmbeddingCount   int
	ProcessedAt      *time.Time
	Stages           DocumentStages
	CreatedAt        time.Time
	UpdatedAt        time.Time
}

type TenantAuthenticator interface {
	AuthenticateTenantKey(ctx context.Context, keyHash string) (Tenant, error)
}

// RateLimitCounter increments the per-tenant fixed-window request counter for a bucket.
type RateLimitCounter interface {
	IncrementRateLimitWindow(ctx context.Context, tenantID uuid.UUID, bucket string, windowStart time.Time) (int, error)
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
	FailOutboxEvent(ctx context.Context, eventID uuid.UUID, now time.Time, message string) error
	FailStaleProcessingTasks(ctx context.Context, staleBefore time.Time, now time.Time, limit int) (int, error)
}

// DocumentRepository provides read and terminal-lifecycle operations for documents.
type DocumentRepository interface {
	GetDocument(ctx context.Context, tenantID, documentID uuid.UUID) (DocumentDetail, error)
	ListDocuments(ctx context.Context, tenantID uuid.UUID, limit int, metadataFilter map[string]any) ([]DocumentSummary, error)
	UpdateDocumentMetadata(ctx context.Context, tenantID, documentID uuid.UUID, metadata map[string]any) (DocumentDetail, error)
	DeleteTerminalDocument(ctx context.Context, tenantID, documentID uuid.UUID) (string, error)
	RetryFailedDocument(ctx context.Context, tenantID, documentID uuid.UUID) (DocumentDetail, error)
}
