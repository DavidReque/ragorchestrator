package processing

import (
	"context"
)

type Publisher interface {
	PublishDocumentProcess(context.Context, ProcessEvent) error
	Ping(context.Context) error
}
