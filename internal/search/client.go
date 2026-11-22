package search

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/google/uuid"

	"ragorchestrator/internal/observability"
)

const maxResponseBytes = 1 << 20

type Client struct {
	baseURL string
	http    *http.Client
}

var _ SearchClient = (*Client)(nil)

type searchRequest struct {
	TenantID    uuid.UUID   `json:"tenant_id"`
	Query       string      `json:"query"`
	Limit       int         `json:"limit"`
	DocumentIDs []uuid.UUID `json:"document_ids,omitempty"`
	MinScore    *float64    `json:"min_score,omitempty"`
}

type searchResponse struct {
	Results []Result `json:"results"`
}

func NewClient(baseURL string, timeout time.Duration) (*Client, error) {
	parsed, err := url.Parse(strings.TrimSpace(baseURL))
	if err != nil {
		return nil, fmt.Errorf("parse search service URL: %w", err)
	}
	if (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return nil, fmt.Errorf("search service URL must be an absolute HTTP(S) URL")
	}
	if timeout <= 0 {
		return nil, fmt.Errorf("search service timeout must be greater than zero")
	}
	return &Client{
		baseURL: strings.TrimRight(parsed.String(), "/"),
		http:    &http.Client{Timeout: timeout},
	}, nil
}

func (c *Client) Search(ctx context.Context, tenantID uuid.UUID, query string, limit int, documentIDs []uuid.UUID, minScore *float64) ([]Result, error) {
	body, err := json.Marshal(searchRequest{
		TenantID:    tenantID,
		Query:       query,
		Limit:       limit,
		DocumentIDs: documentIDs,
		MinScore:    minScore,
	})
	if err != nil {
		return nil, fmt.Errorf("marshal search request: %w", err)
	}

	request, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+"/internal/search", bytes.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("create search request: %w", err)
	}
	request.Header.Set("Content-Type", "application/json")
	// Add the request ID to the header if it exists in the context
	if reqID := observability.RequestIDFromContext(ctx); reqID != "" {
		request.Header.Set(observability.HeaderRequestID, reqID)
	}

	response, err := c.http.Do(request)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", ErrUnavailable, err)
	}
	defer response.Body.Close()

	switch response.StatusCode {
	case http.StatusOK:
	case http.StatusBadRequest:
		return nil, ErrInvalidQuery
	case http.StatusNotFound:
		return nil, ErrInactiveTenant
	default:
		return nil, fmt.Errorf("%w: status %d", ErrUnavailable, response.StatusCode)
	}

	var payload searchResponse
	if err := json.NewDecoder(io.LimitReader(response.Body, maxResponseBytes)).Decode(&payload); err != nil {
		return nil, fmt.Errorf("%w: decode response: %v", ErrUnavailable, err)
	}
	return payload.Results, nil
}

func (c *Client) Ping(ctx context.Context) error {
	request, err := http.NewRequestWithContext(ctx, http.MethodGet, c.baseURL+"/readyz", nil)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrUnavailable, err)
	}

	response, err := c.http.Do(request)
	if err != nil {
		return fmt.Errorf("%w: %v", ErrUnavailable, err)
	}
	defer response.Body.Close()

	if response.StatusCode != http.StatusOK {
		return fmt.Errorf("%w: status %d", ErrUnavailable, response.StatusCode)
	}
	return nil
}
