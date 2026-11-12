package answer

import (
	"context"
	"errors"

	"github.com/google/uuid"
)

var (
	ErrInvalidQuery   = errors.New("invalid answer query")
	ErrInactiveTenant = errors.New("inactive tenant")
	ErrUnavailable    = errors.New("answer service unavailable")
)

type Citation struct {
	ID         int       `json:"id"`
	DocumentID uuid.UUID `json:"document_id"`
	Filename   string    `json:"filename"`
	ChunkIndex int       `json:"chunk_index"`
	Content    string    `json:"content"`
	Score      float64   `json:"score"`
}

type Response struct {
	Answer    *string    `json:"answer"`
	Citations []Citation `json:"citations"`
}

type Answerer interface {
	Answer(context.Context, uuid.UUID, string, int, []uuid.UUID) (Response, error)
}
