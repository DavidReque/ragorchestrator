package queue

import (
	"context"

	"github.com/google/uuid"
)

type ProcessEvent struct {
	EventType   string    `json:"event_type"`
	Version     int       `json:"version"`
	TaskID      uuid.UUID `json:"task_id"`
	DocumentID  uuid.UUID `json:"document_id"`
	TenantID    uuid.UUID `json:"tenant_id"`
	StoragePath string    `json:"storage_path"`
}

type Publisher interface {
	PublishDocumentProcess(ctx context.Context, event ProcessEvent) error
	Ping(ctx context.Context) error
}
