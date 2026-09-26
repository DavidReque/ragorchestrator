package processing

import (
	"context"
)

type Publisher interface {
	PublishDocumentProcess(context.Context, ProcessEvent) error
	PublishDocumentChunk(context.Context, ChunkEvent) error
	Ping(context.Context) error
}

type RabbitPublisherConfig struct {
	URL               string
	Exchange          string
	ProcessQueue      string
	ProcessRoutingKey string
	ChunkQueue        string
	ChunkRoutingKey   string
}
