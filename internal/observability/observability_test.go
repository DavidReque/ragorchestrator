package observability

import (
	"bytes"
	"context"
	"encoding/json"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

func TestResolveRequestID(t *testing.T) {
	require.Equal(t, "req-abc_123.45", ResolveRequestID("req-abc_123.45"))
	require.Equal(t, "req-1", ResolveRequestID("  req-1  "))

	maxLen := strings.Repeat("a", 128)
	require.Equal(t, maxLen, ResolveRequestID(maxLen))

	invalidInputs := []string{
		"",
		"   ",
		"bad\r\nid",
		"has space",
		strings.Repeat("a", 129),
	}
	for _, raw := range invalidInputs {
		got := ResolveRequestID(raw)
		parsed, err := uuid.Parse(got)
		require.NoError(t, err, "expected valid UUID for invalid input %q, got %q", raw, got)
		require.NotEqual(t, uuid.Nil, parsed)
	}
}

func TestTenantRecorder(t *testing.T) {
	tenantID := uuid.New()

	ctx := WithTenantRecorder(context.Background())
	SetTenantID(ctx, tenantID)

	got, ok := RecordedTenantID(ctx)
	require.True(t, ok)
	require.Equal(t, tenantID, got)

	// Calling SetTenantID without a recorder in context must be a safe no-op.
	noRecorderCtx := context.Background()
	SetTenantID(noRecorderCtx, tenantID)
	got, ok = RecordedTenantID(noRecorderCtx)
	require.False(t, ok)
	require.Equal(t, uuid.Nil, got)
}

func TestNormalizeRoute(t *testing.T) {
	docID := uuid.NewString()
	tests := []struct {
		path string
		want string
	}{
		{path: "/upload", want: "/upload"},
		{path: "/documents", want: "/documents"},
		{path: "/documents/" + docID, want: "/documents/{id}"},
		{path: "/documents/" + docID + "/retry", want: "/documents/{id}/retry"},
		{path: "/search", want: "/search"},
		{path: "/answer", want: "/answer"},
		{path: "/admin/tenants", want: "/admin/*"},
		{path: "/admin", want: "/admin/*"},
		{path: "/healthz", want: "/healthz"},
		{path: "/readyz", want: "/readyz"},
		{path: "/metrics", want: "/metrics"},
		{path: "/unknown/path", want: "other"},
	}

	for _, tc := range tests {
		require.Equal(t, tc.want, NormalizeRoute(tc.path), "path=%s", tc.path)
	}
}

func TestMetricsRenderPrometheusFormat(t *testing.T) {
	m := NewMetrics()
	m.ObserveHTTPRequest("POST", "/search", 200, 150*time.Millisecond)
	m.IncOutboxEvent("document.process", "published")
	m.IncOutboxEvent("document.process", "retry")
	m.AddStaleTasksFailed(2)

	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodGet, "/metrics", nil)
	m.Handler().ServeHTTP(rec, req)

	require.Equal(t, http.StatusOK, rec.Code)
	require.Equal(t, "text/plain; version=0.0.4; charset=utf-8", rec.Header().Get("Content-Type"))

	body := rec.Body.String()
	expectedLines := []string{
		`# TYPE rag_api_http_requests_total counter`,
		`rag_api_http_requests_total{method="POST",route="/search",status="200"} 1`,
		`# TYPE rag_api_http_request_duration_seconds histogram`,
		`rag_api_http_request_duration_seconds_bucket{method="POST",route="/search",le="0.1"} 0`,
		`rag_api_http_request_duration_seconds_bucket{method="POST",route="/search",le="0.25"} 1`,
		`rag_api_http_request_duration_seconds_bucket{method="POST",route="/search",le="+Inf"} 1`,
		`rag_api_http_request_duration_seconds_sum{method="POST",route="/search"} 0.15`,
		`rag_api_http_request_duration_seconds_count{method="POST",route="/search"} 1`,
		`# TYPE rag_api_outbox_events_total counter`,
		`rag_api_outbox_events_total{event_type="document.process",outcome="published"} 1`,
		`rag_api_outbox_events_total{event_type="document.process",outcome="retry"} 1`,
		`# TYPE rag_api_stale_tasks_failed_total counter`,
		`rag_api_stale_tasks_failed_total 2`,
	}
	for _, line := range expectedLines {
		require.Contains(t, body, line)
	}
}

func TestMiddlewareCorrelatesLogsAndMetrics(t *testing.T) {
	var logBuf bytes.Buffer
	logger := slog.New(slog.NewJSONHandler(&logBuf, nil))
	metrics := NewMetrics()
	tenantID := uuid.New()

	next := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/metrics" {
			metrics.Handler().ServeHTTP(w, r)
			return
		}
		require.Equal(t, "req-trace-42", RequestIDFromContext(r.Context()))
		SetTenantID(r.Context(), tenantID)
		w.WriteHeader(http.StatusCreated)
	})

	handler := Middleware(logger, metrics, next)

	rec := httptest.NewRecorder()
	req := httptest.NewRequest(http.MethodPost, "/upload", nil)
	req.Header.Set(HeaderRequestID, "req-trace-42")
	handler.ServeHTTP(rec, req)

	require.Equal(t, http.StatusCreated, rec.Code)
	require.Equal(t, "req-trace-42", rec.Header().Get(HeaderRequestID))

	var logEntry map[string]any
	require.NoError(t, json.Unmarshal(bytes.TrimSpace(logBuf.Bytes()), &logEntry))
	require.Equal(t, "req-trace-42", logEntry["request_id"])
	require.Equal(t, tenantID.String(), logEntry["tenant_id"])
	require.Equal(t, "POST", logEntry["method"])
	require.Equal(t, "/upload", logEntry["route"])
	require.Equal(t, float64(http.StatusCreated), logEntry["status"])

	durationMS, ok := logEntry["duration_ms"].(float64)
	require.True(t, ok, "expected numeric duration_ms in log entry")
	require.GreaterOrEqual(t, durationMS, float64(0))

	// Scraping GET /metrics must not increment rag_api_http_requests_total.
	metricsRec := httptest.NewRecorder()
	metricsReq := httptest.NewRequest(http.MethodGet, "/metrics", nil)
	handler.ServeHTTP(metricsRec, metricsReq)
	require.Equal(t, http.StatusOK, metricsRec.Code)
	require.NotEmpty(t, metricsRec.Header().Get(HeaderRequestID))

	rendered := metrics.Render()
	require.Contains(t, rendered, `rag_api_http_requests_total{method="POST",route="/upload",status="201"} 1`)
	require.NotContains(t, rendered, `route="/metrics"`)
}
