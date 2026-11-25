package processing

import "ragorchestrator/internal/store"

const (
	ProcessEventType = store.EventTypeProcess
	ChunkEventType   = store.EventTypeChunk
	EmbedEventType   = store.EventTypeEmbed
)

type ProcessEvent = store.ProcessEventPayload
type ChunkEvent = store.TaskEventPayload
type EmbedEvent = store.TaskEventPayload
