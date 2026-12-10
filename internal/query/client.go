package query

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"

	"ragorchestrator/internal/observability"
)

// MaxResponseBytes caps the response body size read from internal search/answer endpoints.
const MaxResponseBytes int64 = 1 << 20

// PostInternalStream marshals payload as JSON, forwards X-Request-ID from ctx if present,
// executes a POST to endpoint, maps non-200 HTTP status codes to caller-supplied errors,
// and returns the open response body on 200 OK.
func PostInternalStream(
	ctx context.Context,
	httpClient *http.Client,
	endpoint string,
	payload InternalRequest,
	errInvalid, errInactive, errUnavailable error,
) (io.ReadCloser, error) {
	body, err := json.Marshal(payload)
	if err != nil {
		return nil, fmt.Errorf("marshal request: %w", err)
	}

	request, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return nil, fmt.Errorf("create request: %w", err)
	}
	request.Header.Set("Content-Type", "application/json")
	if reqID := observability.RequestIDFromContext(ctx); reqID != "" {
		request.Header.Set(observability.HeaderRequestID, reqID)
	}

	response, err := httpClient.Do(request)
	if err != nil {
		return nil, fmt.Errorf("%w: %v", errUnavailable, err)
	}

	switch response.StatusCode {
	case http.StatusOK:
		return response.Body, nil
	case http.StatusBadRequest:
		response.Body.Close()
		return nil, errInvalid
	case http.StatusNotFound:
		response.Body.Close()
		return nil, errInactive
	default:
		response.Body.Close()
		return nil, fmt.Errorf("%w: status %d", errUnavailable, response.StatusCode)
	}
}

// PostInternal marshals payload as JSON, forwards X-Request-ID from ctx if present,
// executes a POST to endpoint, maps HTTP status codes to caller-supplied errors, and
// decodes the JSON response into out.
func PostInternal(
	ctx context.Context,
	httpClient *http.Client,
	endpoint string,
	payload InternalRequest,
	out any,
	errInvalid, errInactive, errUnavailable error,
) error {
	responseBody, err := PostInternalStream(ctx, httpClient, endpoint, payload, errInvalid, errInactive, errUnavailable)
	if err != nil {
		return err
	}
	defer responseBody.Close()

	if err := json.NewDecoder(io.LimitReader(responseBody, MaxResponseBytes)).Decode(out); err != nil {
		return fmt.Errorf("%w: decode response: %v", errUnavailable, err)
	}
	return nil
}
