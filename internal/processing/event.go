package processing

import (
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
