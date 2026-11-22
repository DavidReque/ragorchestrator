package observability

import (
	"context"
	"strings"
	"sync"

	"github.com/google/uuid"
)

const (
	// HeaderRequestID is the HTTP header used to correlate requests across services.
	HeaderRequestID    = "X-Request-ID"
	maxRequestIDLength = 128
)

type requestIDContextKey struct{}
type tenantRecorderContextKey struct{}

type tenantRecorder struct {
	mu  sync.Mutex
	id  uuid.UUID
	set bool
}

// ResolveRequestID validates an incoming request ID and falls back to a new UUID v4 when invalid.
func ResolveRequestID(value string) string {
	trimmed := strings.TrimSpace(value)
	if isValidRequestID(trimmed) {
		return trimmed
	}
	return uuid.NewString()
}

func isValidRequestID(value string) bool {
	if len(value) == 0 || len(value) > maxRequestIDLength {
		return false
	}
	for i := 0; i < len(value); i++ {
		if value[i] < 0x21 || value[i] > 0x7E {
			return false
		}
	}
	return true
}

// WithRequestID returns a copy of ctx carrying the given request ID.
func WithRequestID(ctx context.Context, requestID string) context.Context {
	return context.WithValue(ctx, requestIDContextKey{}, requestID)
}

// RequestIDFromContext returns the request ID stored in ctx, if any.
func RequestIDFromContext(ctx context.Context) string {
	if ctx == nil {
		return ""
	}
	requestID, _ := ctx.Value(requestIDContextKey{}).(string)
	return requestID
}

// WithTenantRecorder attaches a mutable tenant ID slot to ctx so inner auth middleware can report the authenticated tenant to outer logging middleware.
func WithTenantRecorder(ctx context.Context) context.Context {
	return context.WithValue(ctx, tenantRecorderContextKey{}, &tenantRecorder{})
}

// SetTenantID records tenantID in the context's tenant recorder when present.
func SetTenantID(ctx context.Context, tenantID uuid.UUID) {
	if ctx == nil || tenantID == uuid.Nil {
		return
	}
	rec, ok := ctx.Value(tenantRecorderContextKey{}).(*tenantRecorder)
	if !ok || rec == nil {
		return
	}
	rec.mu.Lock()
	rec.id = tenantID
	rec.set = true
	rec.mu.Unlock()
}

// RecordedTenantID returns the tenant ID recorded in ctx, if any.
func RecordedTenantID(ctx context.Context) (uuid.UUID, bool) {
	if ctx == nil {
		return uuid.Nil, false
	}
	rec, ok := ctx.Value(tenantRecorderContextKey{}).(*tenantRecorder)
	if !ok || rec == nil {
		return uuid.Nil, false
	}
	rec.mu.Lock()
	defer rec.mu.Unlock()
	if !rec.set {
		return uuid.Nil, false
	}
	return rec.id, true
}
