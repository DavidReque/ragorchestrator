// Package ratelimit provides per-tenant fixed-window rate limiting for public endpoints.
package ratelimit

import (
	"math"
	"net/http"
	"strconv"
	"time"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/store"
)

const (
	BucketUpload = "upload"
	BucketSearch = "search"
	BucketAnswer = "answer"

	window = time.Minute
)

func Middleware(counter store.RateLimitCounter, bucket string, limit int, clock func() time.Time, next http.Handler) http.Handler {
	if limit == 0 {
		return next
	}

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		tenantID, ok := auth.TenantIDFromContext(r.Context())
		if !ok {
			httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
			return
		}

		now := clock().UTC()
		windowStart := now.Truncate(window)

		count, err := counter.IncrementRateLimitWindow(r.Context(), tenantID, bucket, windowStart)
		if err != nil {
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
			return
		}

		// Set the rate limit headers
		if count > limit {
			w.Header().Set("Retry-After", strconv.Itoa(retryAfterSeconds(now, windowStart)))
			httpjson.WriteError(w, http.StatusTooManyRequests, "rate_limited")
			return
		}

		next.ServeHTTP(w, r)
	})
}

// retryAfterSeconds calculates the number of seconds until the next window starts, clamped to [1, 60].
func retryAfterSeconds(now, windowStart time.Time) int {
	seconds := int(math.Ceil(windowStart.Add(window).Sub(now).Seconds()))
	if seconds < 1 {
		return 1
	}
	if seconds > 60 {
		return 60
	}
	return seconds
}
