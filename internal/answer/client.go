package answer

import (
	"context"
	"errors"
	"fmt"
	"io"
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

var _ Answerer = (*Client)(nil)

func NewClient(baseURL string, timeout time.Duration) (*Client, error) {
	parsedURL, err := query.ParseHTTPURL(baseURL)
	if err != nil {
		if errors.Is(err, query.ErrInvalidHTTPURL) {
			return nil, fmt.Errorf("answer service URL must be an absolute HTTP(S) URL")
		}
		return nil, fmt.Errorf("parse answer service URL: %w", err)
	}
	if timeout <= 0 {
		return nil, fmt.Errorf("answer service timeout must be greater than zero")
	}
	return &Client{
		baseURL: strings.TrimRight(parsedURL, "/"),
		http:    &http.Client{Timeout: timeout},
	}, nil
}

func (c *Client) Answer(ctx context.Context, tenantID uuid.UUID, queryText string, limit int, documentIDs []uuid.UUID, minScore *float64, mode string, rerank bool, metadataFilter map[string]any) (Response, error) {
	var payload Response
	err := query.PostInternal(
		ctx,
		c.http,
		c.baseURL+"/internal/answer",
		internalRequest(tenantID, queryText, limit, documentIDs, minScore, mode, rerank, metadataFilter, false),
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

func (c *Client) AnswerStream(ctx context.Context, tenantID uuid.UUID, queryText string, limit int, documentIDs []uuid.UUID, minScore *float64, mode string, rerank bool, metadataFilter map[string]any) (io.ReadCloser, error) {
	return query.PostInternalStream(
		ctx,
		c.http,
		c.baseURL+"/internal/answer",
		internalRequest(tenantID, queryText, limit, documentIDs, minScore, mode, rerank, metadataFilter, true),
		ErrInvalidQuery,
		ErrInactiveTenant,
		ErrUnavailable,
	)
}

func internalRequest(tenantID uuid.UUID, queryText string, limit int, documentIDs []uuid.UUID, minScore *float64, mode string, rerank bool, metadataFilter map[string]any, stream bool) query.InternalRequest {
	return query.InternalRequest{
		TenantID:       tenantID,
		Query:          queryText,
		Limit:          limit,
		DocumentIDs:    documentIDs,
		MinScore:       minScore,
		Mode:           mode,
		Rerank:         rerank,
		MetadataFilter: metadataFilter,
		Stream:         stream,
	}
}
