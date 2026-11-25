package store

import (
	"encoding/json"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

func TestBoundErrorMessageTruncatesByRunes(t *testing.T) {
	short := "short error message"
	require.Equal(t, short, BoundErrorMessage(short))

	exact := strings.Repeat("a", MaxErrorMessageRunes)
	require.Equal(t, exact, BoundErrorMessage(exact))

	multibyte := strings.Repeat("é", MaxErrorMessageRunes+6)
	bounded := BoundErrorMessage(multibyte)
	require.Len(t, []rune(bounded), MaxErrorMessageRunes)
	require.Equal(t, strings.Repeat("é", MaxErrorMessageRunes), bounded)
}

func TestOutboxPayloadJSONTagsMatchContract(t *testing.T) {
	taskID := uuid.New()
	docID := uuid.New()
	tenantID := uuid.New()

	procBytes, err := json.Marshal(ProcessEventPayload{
		EventType:   EventTypeProcess,
		Version:     1,
		TaskID:      taskID,
		DocumentID:  docID,
		TenantID:    tenantID,
		StoragePath: "/uploads/doc.pdf",
	})
	require.NoError(t, err)

	var procMap map[string]any
	require.NoError(t, json.Unmarshal(procBytes, &procMap))
	require.Equal(t, map[string]any{
		"event_type":   EventTypeProcess,
		"version":      float64(1),
		"task_id":      taskID.String(),
		"document_id":  docID.String(),
		"tenant_id":    tenantID.String(),
		"storage_path": "/uploads/doc.pdf",
	}, procMap)

	taskBytes, err := json.Marshal(TaskEventPayload{
		EventType:  EventTypeChunk,
		Version:    1,
		TaskID:     taskID,
		DocumentID: docID,
		TenantID:   tenantID,
	})
	require.NoError(t, err)

	var taskMap map[string]any
	require.NoError(t, json.Unmarshal(taskBytes, &taskMap))
	require.Equal(t, map[string]any{
		"event_type":  EventTypeChunk,
		"version":     float64(1),
		"task_id":     taskID.String(),
		"document_id": docID.String(),
		"tenant_id":   tenantID.String(),
	}, taskMap)
	_, hasStoragePath := taskMap["storage_path"]
	require.False(t, hasStoragePath)
}
