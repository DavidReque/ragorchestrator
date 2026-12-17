package answer

import (
	"context"
	"io"
	"net/http"
	"time"

	"github.com/google/uuid"

	"ragorchestrator/internal/query"
)

type Client struct {
	baseURL string
	http    *http.Client
}

var _ Answerer = (*Client)(nil)

func NewClient(baseURL string, timeout time.Duration) (*Client, error) {
	normalizedURL, httpClient, err := query.NewHTTPClient(baseURL, "answer", timeout)
	if err != nil {
		return nil, err
	}
	return &Client{
		baseURL: normalizedURL,
		http:    httpClient,
	}, nil
}

func (c *Client) Answer(ctx context.Context, tenantID uuid.UUID, params query.Params) (Response, error) {
	var payload Response
	err := query.PostInternal(
		ctx,
		c.http,
		c.baseURL+"/internal/answer",
		params.ToInternalRequest(tenantID, false),
		&payload,
		ErrInvalidQuery,
		ErrInactiveTenant,
		ErrUnavailable,
	)
	if err != nil {
		return Response{}, err
	}
	if payload.Citations == nil {
		payload.Citations = []Citation{}
	}
	return payload, nil
}

func (c *Client) AnswerStream(ctx context.Context, tenantID uuid.UUID, params query.Params) (io.ReadCloser, error) {
	return query.PostInternalStream(
		ctx,
		c.http,
		c.baseURL+"/internal/answer",
		params.ToInternalRequest(tenantID, true),
		ErrInvalidQuery,
		ErrInactiveTenant,
		ErrUnavailable,
	)
}
