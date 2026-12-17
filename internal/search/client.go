package search

import (
	"context"
	"fmt"
	"net/http"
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
	normalizedURL, httpClient, err := query.NewHTTPClient(baseURL, "search", timeout)
	if err != nil {
		return nil, err
	}
	return &Client{
		baseURL: normalizedURL,
		http:    httpClient,
	}, nil
}

func (c *Client) Search(ctx context.Context, tenantID uuid.UUID, params query.Params) ([]Result, error) {
	var payload searchResponse
	err := query.PostInternal(
		ctx,
		c.http,
		c.baseURL+"/internal/search",
		params.ToInternalRequest(tenantID, false),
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
