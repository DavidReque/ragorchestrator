package search

import (
	"context"
	"errors"
	"fmt"
	"net/http"
	"strings"
	"time"

	"github.com/google/uuid"

	"ragorchestrator/internal/query"
)

type Client struct {
	baseURL string
	http    *http.Client
}

var _ SearchClient = (*Client)(nil)

type searchResponse struct {
	Results []Result `json:"results"`
}

func NewClient(baseURL string, timeout time.Duration) (*Client, error) {
	parsedURL, err := query.ParseHTTPURL(baseURL)
	if err != nil {
		if errors.Is(err, query.ErrInvalidHTTPURL) {
			return nil, fmt.Errorf("search service URL must be an absolute HTTP(S) URL")
		}
		return nil, fmt.Errorf("parse search service URL: %w", err)
	}
	if timeout <= 0 {
		return nil, fmt.Errorf("search service timeout must be greater than zero")
	}
	return &Client{
		baseURL: strings.TrimRight(parsedURL, "/"),
		http:    &http.Client{Timeout: timeout},
	}, nil
}

func (c *Client) Search(ctx context.Context, tenantID uuid.UUID, queryText string, limit int, documentIDs []uuid.UUID, minScore *float64, mode string, rerank bool, metadataFilter map[string]any) ([]Result, error) {
	var payload searchResponse
	err := query.PostInternal(
		ctx,
		c.http,
		c.baseURL+"/internal/search",
		query.InternalRequest{
			TenantID:       tenantID,
			Query:          queryText,
			Limit:          limit,
			DocumentIDs:    documentIDs,
			MinScore:       minScore,
			Mode:           mode,
			Rerank:         rerank,
			MetadataFilter: metadataFilter,
		},
		&payload,
		ErrInvalidQuery,
		ErrInactiveTenant,
		ErrUnavailable,
	)
	if err != nil {
		return nil, err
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
