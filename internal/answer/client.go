package answer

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

var _ Answerer = (*Client)(nil)

type answerRequest struct {
	TenantID    uuid.UUID   `json:"tenant_id"`
	Query       string      `json:"query"`
	Limit       int         `json:"limit"`
	DocumentIDs []uuid.UUID `json:"document_ids,omitempty"`
	MinScore    *float64    `json:"min_score,omitempty"`
}

func NewClient(baseURL string, timeout time.Duration) (*Client, error) {
	parsed, err := url.Parse(strings.TrimSpace(baseURL))
	if err != nil {
		return nil, fmt.Errorf("parse answer service URL: %w", err)
	}
	if (parsed.Scheme != "http" && parsed.Scheme != "https") || parsed.Host == "" {
		return nil, fmt.Errorf("answer service URL must be an absolute HTTP(S) URL")
	}
	if timeout <= 0 {
		return nil, fmt.Errorf("answer service timeout must be greater than zero")
	}
	return &Client{
		baseURL: strings.TrimRight(parsed.String(), "/"),
		http:    &http.Client{Timeout: timeout},
	}, nil
}

func (c *Client) Answer(ctx context.Context, tenantID uuid.UUID, query string, limit int, documentIDs []uuid.UUID, minScore *float64) (Response, error) {
	body, err := json.Marshal(answerRequest{
		TenantID:    tenantID,
		Query:       query,
		Limit:       limit,
		DocumentIDs: documentIDs,
		MinScore:    minScore,
	})
	if err != nil {
		return Response{}, fmt.Errorf("marshal answer request: %w", err)
	}

	httpRequest, err := http.NewRequestWithContext(ctx, http.MethodPost, c.baseURL+"/internal/answer", bytes.NewReader(body))
	if err != nil {
		return Response{}, fmt.Errorf("create answer request: %w", err)
	}
	httpRequest.Header.Set("Content-Type", "application/json")
	// Add the request ID header if it exists in the context
	if reqID := observability.RequestIDFromContext(ctx); reqID != "" {
		httpRequest.Header.Set(observability.HeaderRequestID, reqID)
	}

	response, err := c.http.Do(httpRequest)
	if err != nil {
		return Response{}, fmt.Errorf("%w: %v", ErrUnavailable, err)
	}
	defer response.Body.Close()

	switch response.StatusCode {
	case http.StatusOK:
	case http.StatusBadRequest:
		return Response{}, ErrInvalidQuery
	case http.StatusNotFound:
		return Response{}, ErrInactiveTenant
	default:
		return Response{}, fmt.Errorf("%w: status %d", ErrUnavailable, response.StatusCode)
	}

	var payload Response
	if err := json.NewDecoder(io.LimitReader(response.Body, maxResponseBytes)).Decode(&payload); err != nil {
		return Response{}, fmt.Errorf("%w: decode response: %v", ErrUnavailable, err)
	}
	if payload.Citations == nil {
		payload.Citations = []Citation{}
	}
	return payload, nil
}
