package auth

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/observability"
	"ragorchestrator/internal/store"
)

type fakeTenantAuthenticator struct {
	fn func(ctx context.Context, keyHash string) (store.Tenant, error)
}

func (f fakeTenantAuthenticator) AuthenticateTenantKey(ctx context.Context, keyHash string) (store.Tenant, error) {
	return f.fn(ctx, keyHash)
}

func TestRequireTenantRejectsMissingOrInvalidCredentials(t *testing.T) {
	validKey := "rag_" + strings.Repeat("a", 64)

	tests := []struct {
		name          string
		authorization string
		authErr       error
		wantStatus    int
		wantError     string
	}{
		{
			name:          "missing authorization header",
			authorization: "",
			wantStatus:    http.StatusUnauthorized,
			wantError:     "unauthorized",
		},
		{
			name:          "non bearer scheme",
			authorization: "Basic dXNlcjpwYXNz",
			wantStatus:    http.StatusUnauthorized,
			wantError:     "unauthorized",
		},
		{
			name:          "malformed bearer token",
			authorization: "Bearer not-a-rag-key",
			wantStatus:    http.StatusUnauthorized,
			wantError:     "unauthorized",
		},
		{
			name:          "unknown or revoked key",
			authorization: "Bearer " + validKey,
			authErr:       store.ErrInvalidAPIKey,
			wantStatus:    http.StatusUnauthorized,
			wantError:     "unauthorized",
		},
		{
			name:          "inactive tenant",
			authorization: "Bearer " + validKey,
			authErr:       store.ErrInactiveTenant,
			wantStatus:    http.StatusNotFound,
			wantError:     "tenant_inactive",
		},
		{
			name:          "repository failure",
			authorization: "Bearer " + validKey,
			authErr:       errors.New("db down"),
			wantStatus:    http.StatusServiceUnavailable,
			wantError:     "service_unavailable",
		},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			nextCalled := false
			authenticator := fakeTenantAuthenticator{
				fn: func(_ context.Context, _ string) (store.Tenant, error) {
					return store.Tenant{}, test.authErr
				},
			}
			handler := RequireTenant(authenticator, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				nextCalled = true
				w.WriteHeader(http.StatusOK)
			}))

			req := httptest.NewRequest(http.MethodPost, "/search", nil)
			if test.authorization != "" {
				req.Header.Set("Authorization", test.authorization)
			}
			rec := httptest.NewRecorder()

			handler.ServeHTTP(rec, req)

			require.False(t, nextCalled)
			require.Equal(t, test.wantStatus, rec.Code)
			var body map[string]string
			require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &body))
			require.Equal(t, map[string]string{"error": test.wantError}, body)
		})
	}
}

func TestRequireTenantInjectsContextAndEnforcesOptionalTenantHeaderMatch(t *testing.T) {
	tenantID := uuid.New()
	rawKey, _, expectedHash, err := GenerateAPIKey()
	require.NoError(t, err)

	authenticator := fakeTenantAuthenticator{
		fn: func(_ context.Context, keyHash string) (store.Tenant, error) {
			require.Equal(t, expectedHash, keyHash)
			return store.Tenant{ID: tenantID, IsActive: true}, nil
		},
	}

	t.Run("no X-Tenant-ID header succeeds and injects tenant ID", func(t *testing.T) {
		var gotTenantID uuid.UUID
		var gotOK bool
		handler := RequireTenant(authenticator, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			gotTenantID, gotOK = TenantIDFromContext(r.Context())
			w.WriteHeader(http.StatusOK)
		}))

		req := httptest.NewRequest(http.MethodPost, "/search", nil)
		req.Header.Set("Authorization", "bearer "+rawKey)
		rec := httptest.NewRecorder()

		handler.ServeHTTP(rec, req)

		require.Equal(t, http.StatusOK, rec.Code)
		require.True(t, gotOK)
		require.Equal(t, tenantID, gotTenantID)
	})

	t.Run("matching X-Tenant-ID header (case-insensitive) succeeds", func(t *testing.T) {
		nextCalled := false
		handler := RequireTenant(authenticator, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			nextCalled = true
			w.WriteHeader(http.StatusOK)
		}))

		req := httptest.NewRequest(http.MethodPost, "/search", nil)
		req.Header.Set("Authorization", "Bearer "+rawKey)
		req.Header.Set("X-Tenant-ID", strings.ToUpper(tenantID.String()))
		rec := httptest.NewRecorder()

		handler.ServeHTTP(rec, req)

		require.Equal(t, http.StatusOK, rec.Code)
		require.True(t, nextCalled)
	})

	t.Run("malformed X-Tenant-ID header is rejected with 401", func(t *testing.T) {
		nextCalled := false
		handler := RequireTenant(authenticator, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			nextCalled = true
			w.WriteHeader(http.StatusOK)
		}))

		req := httptest.NewRequest(http.MethodPost, "/search", nil)
		req.Header.Set("Authorization", "Bearer "+rawKey)
		req.Header.Set("X-Tenant-ID", "not-a-uuid")
		rec := httptest.NewRecorder()

		handler.ServeHTTP(rec, req)

		require.False(t, nextCalled)
		require.Equal(t, http.StatusUnauthorized, rec.Code)
	})

	t.Run("mismatched X-Tenant-ID header is rejected with 401", func(t *testing.T) {
		nextCalled := false
		handler := RequireTenant(authenticator, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			nextCalled = true
			w.WriteHeader(http.StatusOK)
		}))

		req := httptest.NewRequest(http.MethodPost, "/search", nil)
		req.Header.Set("Authorization", "Bearer "+rawKey)
		req.Header.Set("X-Tenant-ID", uuid.NewString())
		rec := httptest.NewRecorder()

		handler.ServeHTTP(rec, req)

		require.False(t, nextCalled)
		require.Equal(t, http.StatusUnauthorized, rec.Code)
	})
}

func TestRequireTenantRecordsTenantIDForObservability(t *testing.T) {
	tenantID := uuid.New()
	rawKey, _, _, err := GenerateAPIKey()
	require.NoError(t, err)

	authenticator := fakeTenantAuthenticator{
		fn: func(_ context.Context, _ string) (store.Tenant, error) {
			return store.Tenant{ID: tenantID, IsActive: true}, nil
		},
	}

	handler := RequireTenant(authenticator, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))

	ctx := observability.WithTenantRecorder(context.Background())
	req := httptest.NewRequest(http.MethodPost, "/search", nil).WithContext(ctx)
	req.Header.Set("Authorization", "Bearer "+rawKey)
	rec := httptest.NewRecorder()

	handler.ServeHTTP(rec, req)

	require.Equal(t, http.StatusOK, rec.Code)
	gotTenantID, ok := observability.RecordedTenantID(ctx)
	require.True(t, ok)
	require.Equal(t, tenantID, gotTenantID)
}

func TestExtractBearerToken(t *testing.T) {
	tests := []struct {
		name      string
		header    string
		wantToken string
		wantOK    bool
	}{
		{name: "standard Bearer", header: "Bearer tok", wantToken: "tok", wantOK: true},
		{name: "lowercase bearer", header: "bearer tok", wantToken: "tok", wantOK: true},
		{name: "extra spaces", header: "  Bearer   tok  ", wantToken: "tok", wantOK: true},
		{name: "missing token", header: "Bearer ", wantToken: "", wantOK: false},
		{name: "wrong scheme", header: "Basic tok", wantToken: "", wantOK: false},
		{name: "empty header", header: "", wantToken: "", wantOK: false},
	}

	for _, tc := range tests {
		t.Run(tc.name, func(t *testing.T) {
			token, ok := ExtractBearerToken(tc.header)
			require.Equal(t, tc.wantOK, ok)
			require.Equal(t, tc.wantToken, token)
		})
	}
}
