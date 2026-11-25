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
	body, err := json.Marshal(payload)
	if err != nil {
		return fmt.Errorf("marshal request: %w", err)
	}

	request, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("create request: %w", err)
	}
	request.Header.Set("Content-Type", "application/json")
	if reqID := observability.RequestIDFromContext(ctx); reqID != "" {
		request.Header.Set(observability.HeaderRequestID, reqID)
	}

	response, err := httpClient.Do(request)
	if err != nil {
		return fmt.Errorf("%w: %v", errUnavailable, err)
	}
	defer response.Body.Close()

	switch response.StatusCode {
	case http.StatusOK:
	case http.StatusBadRequest:
		return errInvalid
	case http.StatusNotFound:
		return errInactive
	default:
		return fmt.Errorf("%w: status %d", errUnavailable, response.StatusCode)
	}

	if err := json.NewDecoder(io.LimitReader(response.Body, MaxResponseBytes)).Decode(out); err != nil {
		return fmt.Errorf("%w: decode response: %v", errUnavailable, err)
	}
	return nil
}
