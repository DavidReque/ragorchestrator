package observability

import (
	"log/slog"
	"net/http"
	"strings"
	"time"
)

// NormalizeRoute maps raw HTTP request paths to low-cardinality route templates.
func NormalizeRoute(path string) string {
	switch path {
	case "/upload", "/documents", "/search", "/answer", "/healthz", "/readyz", "/metrics":
		return path
	case "/admin":
		return "/admin/*"
	}

	if strings.HasPrefix(path, "/admin/") {
		return "/admin/*"
	}

	if strings.HasPrefix(path, "/documents/") {
		rest := strings.TrimPrefix(path, "/documents/")
		parts := strings.Split(rest, "/")
		if len(parts) == 1 && parts[0] != "" {
			return "/documents/{id}"
		}
		if len(parts) == 2 && parts[0] != "" && parts[1] == "retry" {
			return "/documents/{id}/retry"
		}
	}

	return "other"
}

type statusRecorder struct {
	http.ResponseWriter
	status      int
	wroteHeader bool
}

func (r *statusRecorder) WriteHeader(statusCode int) {
	if !r.wroteHeader {
		r.status = statusCode
		r.wroteHeader = true
	}
	r.ResponseWriter.WriteHeader(statusCode)
}

func (r *statusRecorder) Write(p []byte) (int, error) {
	if !r.wroteHeader {
		r.status = http.StatusOK
		r.wroteHeader = true
	}
	return r.ResponseWriter.Write(p)
}

func (r *statusRecorder) Unwrap() http.ResponseWriter {
	return r.ResponseWriter
}

// Middleware resolves X-Request-ID, records HTTP metrics, and emits structured JSON logs.
func Middleware(logger *slog.Logger, metrics *Metrics, next http.Handler) http.Handler {
	if next == nil {
		next = http.NotFoundHandler()
	}

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		requestID := ResolveRequestID(r.Header.Get(HeaderRequestID))
		w.Header().Set(HeaderRequestID, requestID)

		ctx := WithRequestID(r.Context(), requestID)
		ctx = WithTenantRecorder(ctx)

		rec := &statusRecorder{
			ResponseWriter: w,
			status:         http.StatusOK,
		}
		start := time.Now()
		next.ServeHTTP(rec, r.WithContext(ctx))
		duration := time.Since(start)

		route := NormalizeRoute(r.URL.Path)
		if route == "/metrics" {
			return
		}

		if metrics != nil {
			metrics.ObserveHTTPRequest(r.Method, route, rec.status, duration)
		}
		if logger != nil {
			attrs := []any{
				slog.String("request_id", requestID),
				slog.String("method", r.Method),
				slog.String("route", route),
				slog.Int("status", rec.status),
				slog.Int64("duration_ms", duration.Milliseconds()),
			}
			if tenantID, ok := RecordedTenantID(ctx); ok {
				attrs = append(attrs, slog.String("tenant_id", tenantID.String()))
			}
			logger.InfoContext(ctx, "http_request", attrs...)
		}
	})
}
