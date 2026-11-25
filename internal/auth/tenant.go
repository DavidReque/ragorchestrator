package auth

import (
	"context"
	"errors"
	"net/http"
	"strings"

	"github.com/google/uuid"

	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/observability"
	"ragorchestrator/internal/store"
)

type tenantIDContextKey struct{}

func WithTenantID(ctx context.Context, tenantID uuid.UUID) context.Context {
	return context.WithValue(ctx, tenantIDContextKey{}, tenantID)
}

func TenantIDFromContext(ctx context.Context) (uuid.UUID, bool) {
	tenantID, ok := ctx.Value(tenantIDContextKey{}).(uuid.UUID)
	if !ok || tenantID == uuid.Nil {
		return uuid.Nil, false
	}
	return tenantID, true
}

func RequireTenant(authenticator store.TenantAuthenticator, next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		token, ok := ExtractBearerToken(r.Header.Get("Authorization"))
		if !ok {
			httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
			return
		}

		keyHash, err := HashAPIKey(token)
		if err != nil {
			httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
			return
		}

		tenant, err := authenticator.AuthenticateTenantKey(r.Context(), keyHash)
		if err != nil {
			switch {
			case errors.Is(err, store.ErrInvalidAPIKey):
				httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
			case errors.Is(err, store.ErrInactiveTenant):
				httpjson.WriteError(w, http.StatusNotFound, "tenant_inactive")
			default:
				httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
			}
			return
		}

		if headerTenant := strings.TrimSpace(r.Header.Get("X-Tenant-ID")); headerTenant != "" {
			parsedHeaderTenant, err := uuid.Parse(headerTenant)
			if err != nil || parsedHeaderTenant != tenant.ID {
				httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
				return
			}
		}

		// Set the tenant ID in the context for downstream handlers
		observability.SetTenantID(r.Context(), tenant.ID)
		next.ServeHTTP(w, r.WithContext(WithTenantID(r.Context(), tenant.ID)))
	})
}

// ExtractBearerToken extracts a Bearer token from an Authorization header value.
func ExtractBearerToken(header string) (string, bool) {
	parts := strings.Fields(header)
	if len(parts) != 2 || !strings.EqualFold(parts[0], "Bearer") {
		return "", false
	}
	return parts[1], true
}
