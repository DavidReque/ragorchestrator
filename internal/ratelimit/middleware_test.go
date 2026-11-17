package ratelimit

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/auth"
)

type counterCall struct {
	tenantID    uuid.UUID
	bucket      string
	windowStart time.Time
}

type fakeCounter struct {
	counts []int
	err    error
	calls  []counterCall
}

func (f *fakeCounter) IncrementRateLimitWindow(_ context.Context, tenantID uuid.UUID, bucket string, windowStart time.Time) (int, error) {
	f.calls = append(f.calls, counterCall{tenantID: tenantID, bucket: bucket, windowStart: windowStart})
	if f.err != nil {
		return 0, f.err
	}
	count := f.counts[0]
	f.counts = f.counts[1:]
	return count, nil
}

func fixedClock(value time.Time) func() time.Time {
	return func() time.Time { return value }
}

func tenantRequest(tenantID uuid.UUID) *http.Request {
	req := httptest.NewRequest(http.MethodPost, "/answer", nil)
	return req.WithContext(auth.WithTenantID(req.Context(), tenantID))
}

func recordingNext(called *bool) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		*called = true
		w.WriteHeader(http.StatusOK)
	})
}

func requireJSONError(t *testing.T, rec *httptest.ResponseRecorder, status int, message string) {
	t.Helper()
	require.Equal(t, status, rec.Code)
	require.Equal(t, "application/json", rec.Header().Get("Content-Type"))
	var body map[string]string
	require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
	require.Equal(t, map[string]string{"error": message}, body)
}

func TestMiddlewareAllowsUpToLimitThenRejects(t *testing.T) {
	tenantID := uuid.New()
	counter := &fakeCounter{counts: []int{3, 4}}
	now := time.Date(2026, 11, 12, 12, 0, 30, 0, time.UTC)
	called := false
	handler := Middleware(counter, BucketAnswer, 3, fixedClock(now), recordingNext(&called))

	rec := httptest.NewRecorder()
	handler.ServeHTTP(rec, tenantRequest(tenantID))
	require.Equal(t, http.StatusOK, rec.Code)
	require.True(t, called)

	called = false
	rec = httptest.NewRecorder()
	handler.ServeHTTP(rec, tenantRequest(tenantID))
	requireJSONError(t, rec, http.StatusTooManyRequests, "rate_limited")
	require.Equal(t, "30", rec.Header().Get("Retry-After"))
	require.False(t, called)
}

func TestMiddlewarePassesBucketTenantAndTruncatedUTCWindow(t *testing.T) {
	tenantID := uuid.New()
	counter := &fakeCounter{counts: []int{1}}
	local := time.FixedZone("CST", -6*60*60)
	now := time.Date(2026, 11, 12, 12, 34, 56, 789_000_000, local)
	called := false

	Middleware(counter, BucketAnswer, 5, fixedClock(now), recordingNext(&called)).
		ServeHTTP(httptest.NewRecorder(), tenantRequest(tenantID))

	require.Len(t, counter.calls, 1)
	require.Equal(t, tenantID, counter.calls[0].tenantID)
	require.Equal(t, "answer", counter.calls[0].bucket)
	require.Equal(t, time.Date(2026, 11, 12, 18, 34, 0, 0, time.UTC), counter.calls[0].windowStart)
	require.Equal(t, time.UTC, counter.calls[0].windowStart.Location())
}

func TestMiddlewareRetryAfterBounds(t *testing.T) {
	tests := []struct {
		now  time.Time
		want string
	}{
		{time.Date(2026, 11, 12, 12, 0, 59, 900_000_000, time.UTC), "1"},
		{time.Date(2026, 11, 12, 12, 0, 0, 0, time.UTC), "60"},
		{time.Date(2026, 11, 12, 12, 0, 0, 1_000_000, time.UTC), "60"},
		{time.Date(2026, 11, 12, 12, 0, 30, 500_000_000, time.UTC), "30"},
	}
	for _, test := range tests {
		t.Run(test.now.Format(time.RFC3339Nano), func(t *testing.T) {
			counter := &fakeCounter{counts: []int{2}}
			called := false
			rec := httptest.NewRecorder()

			Middleware(counter, BucketSearch, 1, fixedClock(test.now), recordingNext(&called)).
				ServeHTTP(rec, tenantRequest(uuid.New()))

			require.Equal(t, http.StatusTooManyRequests, rec.Code)
			require.Equal(t, test.want, rec.Header().Get("Retry-After"))
		})
	}
}

func TestMiddlewareZeroLimitDisablesWithoutCounter(t *testing.T) {
	counter := &fakeCounter{}
	called := false
	rec := httptest.NewRecorder()

	Middleware(counter, BucketUpload, 0, fixedClock(time.Now()), recordingNext(&called)).
		ServeHTTP(rec, tenantRequest(uuid.New()))

	require.Equal(t, http.StatusOK, rec.Code)
	require.True(t, called)
	require.Empty(t, counter.calls)
}

func TestMiddlewareCounterErrorReturns503(t *testing.T) {
	counter := &fakeCounter{err: errors.New("db down")}
	called := false
	rec := httptest.NewRecorder()

	Middleware(counter, BucketUpload, 10, fixedClock(time.Now()), recordingNext(&called)).
		ServeHTTP(rec, tenantRequest(uuid.New()))

	requireJSONError(t, rec, http.StatusServiceUnavailable, "service_unavailable")
	require.False(t, called)
}

func TestMiddlewareMissingTenantReturns401(t *testing.T) {
	counter := &fakeCounter{}
	called := false
	rec := httptest.NewRecorder()

	Middleware(counter, BucketUpload, 10, fixedClock(time.Now()), recordingNext(&called)).
		ServeHTTP(rec, httptest.NewRequest(http.MethodPost, "/upload", nil))

	requireJSONError(t, rec, http.StatusUnauthorized, "unauthorized")
	require.False(t, called)
	require.Empty(t, counter.calls)
}
