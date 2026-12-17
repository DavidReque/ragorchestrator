package query

import (
	"errors"
	"math"
	"net/url"
	"strings"

	"github.com/google/uuid"

	"ragorchestrator/internal/metadata"
)

// MaxDocumentIDs is the maximum number of document IDs allowed in a single search or answer request.
const MaxDocumentIDs = 50

const (
	// ModeSemantic selects dense vector similarity search.
	ModeSemantic = "semantic"
	// ModeHybrid selects combined dense vector and keyword search.
	ModeHybrid = "hybrid"
)

// ErrInvalidHTTPURL indicates a URL is not an absolute HTTP(S) URL with a non-empty host.
var ErrInvalidHTTPURL = errors.New("must be an absolute HTTP(S) URL")

// Request represents the shared JSON body accepted by public search and answer handlers.
type Request struct {
	Query          string          `json:"query"`
	Limit          *int            `json:"limit"`
	DocumentIDs    *[]string       `json:"document_ids"`
	MinScore       *float64        `json:"min_score"`
	Mode           *string         `json:"mode"`
	Rerank         *bool           `json:"rerank"`
	MetadataFilter *map[string]any `json:"metadata_filter"`
}

// Params holds validated public search or answer query parameters.
type Params struct {
	Query          string
	Limit          int
	DocumentIDs    []uuid.UUID
	MinScore       *float64
	Mode           string
	Rerank         bool
	MetadataFilter map[string]any
}

// ParseParams validates and normalizes a public query Request.
func ParseParams(req Request, defaultLimit, maxLimit int) (Params, bool) {
	q := strings.TrimSpace(req.Query)
	if q == "" {
		return Params{}, false
	}

	limit := defaultLimit
	if req.Limit != nil {
		limit = *req.Limit
		if limit < 1 || limit > maxLimit {
			return Params{}, false
		}
	}

	documentIDs, ok := ParseDocumentIDs(req.DocumentIDs)
	if !ok {
		return Params{}, false
	}

	minScore, ok := ValidateMinScore(req.MinScore)
	if !ok {
		return Params{}, false
	}

	mode, ok := ParseMode(req.Mode)
	if !ok {
		return Params{}, false
	}

	metadataFilter, err := metadata.ValidateFilter(req.MetadataFilter)
	if err != nil {
		return Params{}, false
	}

	return Params{
		Query:          q,
		Limit:          limit,
		DocumentIDs:    documentIDs,
		MinScore:       minScore,
		Mode:           mode,
		Rerank:         ParseRerank(req.Rerank),
		MetadataFilter: metadataFilter,
	}, true
}

// ToInternalRequest converts Params into the internal service request payload.
func (p Params) ToInternalRequest(tenantID uuid.UUID, stream bool) InternalRequest {
	return InternalRequest{
		TenantID:       tenantID,
		Query:          p.Query,
		Limit:          p.Limit,
		DocumentIDs:    p.DocumentIDs,
		MinScore:       p.MinScore,
		Mode:           p.Mode,
		Rerank:         p.Rerank,
		MetadataFilter: p.MetadataFilter,
		Stream:         stream,
	}
}

// InternalRequest represents the shared JSON payload sent to internal search and answer endpoints.
type InternalRequest struct {
	TenantID       uuid.UUID      `json:"tenant_id"`
	Query          string         `json:"query"`
	Limit          int            `json:"limit"`
	DocumentIDs    []uuid.UUID    `json:"document_ids,omitempty"`
	MinScore       *float64       `json:"min_score,omitempty"`
	Mode           string         `json:"mode,omitempty"`
	Rerank         bool           `json:"rerank,omitempty"`
	MetadataFilter map[string]any `json:"metadata_filter,omitempty"`
	Stream         bool           `json:"stream,omitempty"`
}

// ParseDocumentIDs parses and deduplicates a slice of UUID strings, preserving order.
// Returns (nil, true) when raw or *raw is nil, and (nil, false) when empty, oversized, or invalid.
func ParseDocumentIDs(raw *[]string) ([]uuid.UUID, bool) {
	if raw == nil || *raw == nil {
		return nil, true
	}
	list := *raw
	if len(list) < 1 || len(list) > MaxDocumentIDs {
		return nil, false
	}
	seen := make(map[uuid.UUID]struct{}, len(list))
	deduped := make([]uuid.UUID, 0, len(list))
	for _, item := range list {
		parsed, err := uuid.Parse(strings.TrimSpace(item))
		if err != nil {
			return nil, false
		}
		if _, exists := seen[parsed]; !exists {
			seen[parsed] = struct{}{}
			deduped = append(deduped, parsed)
		}
	}
	return deduped, true
}

// ValidateMinScore validates that an optional similarity threshold is finite and in [0, 1].
func ValidateMinScore(raw *float64) (*float64, bool) {
	if raw == nil {
		return nil, true
	}
	if math.IsNaN(*raw) || math.IsInf(*raw, 0) || *raw < 0 || *raw > 1 {
		return nil, false
	}
	return raw, true
}

// ParseMode validates an optional query mode using exact match semantics.
// Returns (ModeSemantic, true) when raw is nil, and ("", false) for unsupported values.
func ParseMode(raw *string) (string, bool) {
	if raw == nil {
		return ModeSemantic, true
	}
	switch *raw {
	case ModeSemantic, ModeHybrid:
		return *raw, true
	default:
		return "", false
	}
}

// ParseRerank normalizes an optional rerank flag, defaulting nil to false.
func ParseRerank(raw *bool) bool {
	if raw == nil {
		return false
	}
	return *raw
}

// ParseHTTPURL validates that raw is an absolute http:// or https:// URL with a non-empty host.
func ParseHTTPURL(raw string) (string, error) {
	parsed, err := url.Parse(strings.TrimSpace(raw))
	if err != nil {
		return "", err
	}
	if (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return "", ErrInvalidHTTPURL
	}
	return parsed.String(), nil
}
