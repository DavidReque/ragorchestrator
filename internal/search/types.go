package search

import (
	"context"
	"errors"

	"github.com/google/uuid"
)

var (
	ErrInvalidQuery   = errors.New("invalid search query")
	ErrInactiveTenant = errors.New("inactive tenant")
	ErrUnavailable    = errors.New("search service unavailable")
)

type Result struct {
	DocumentID uuid.UUID `json:"document_id"`
	Filename   string    `json:"filename"`
	ChunkIndex int       `json:"chunk_index"`
	PageStart  int       `json:"page_start"`
	PageEnd    int       `json:"page_end"`
	Content    string    `json:"content"`
	Score      float64   `json:"score"`
}

type Searcher interface {
	Search(context.Context, uuid.UUID, string, int, []uuid.UUID, *float64, string, bool, map[string]any) ([]Result, error)
}

type SearchClient interface {
	Searcher
	Ping(context.Context) error
}
