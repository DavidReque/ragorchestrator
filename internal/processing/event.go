package processing

import (
	"github.com/google/uuid"
)

const (
	ProcessEventType = "document.process"
	ChunkEventType   = "document.chunk"
	EmbedEventType   = "document.embed"
)

type ProcessEvent struct {
	EventType   string    `json:"event_type"`
	Version     int       `json:"version"`
	TaskID      uuid.UUID `json:"task_id"`
	DocumentID  uuid.UUID `json:"document_id"`
	TenantID    uuid.UUID `json:"tenant_id"`
	StoragePath string    `json:"storage_path"`
}

type ChunkEvent struct {
	EventType  string    `json:"event_type"`
	Version    int       `json:"version"`
	TaskID     uuid.UUID `json:"task_id"`
	DocumentID uuid.UUID `json:"document_id"`
	TenantID   uuid.UUID `json:"tenant_id"`
}

type EmbedEvent struct {
	EventType  string    `json:"event_type"`
	Version    int       `json:"version"`
	TaskID     uuid.UUID `json:"task_id"`
	DocumentID uuid.UUID `json:"document_id"`
	TenantID   uuid.UUID `json:"tenant_id"`
}
