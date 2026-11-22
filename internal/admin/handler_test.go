package admin

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/store"
)

type fakeAdminRepo struct {
	createTenantFn func(ctx context.Context, name, slug string) (store.Tenant, error)
	setActiveFn    func(ctx context.Context, tenantID uuid.UUID, isActive bool) (store.Tenant, error)
	createKeyFn    func(ctx context.Context, tenantID uuid.UUID, name, keyPrefix, keyHash string) (store.TenantAPIKey, error)
	revokeKeyFn    func(ctx context.Context, tenantID, keyID uuid.UUID) error
}

func (f *fakeAdminRepo) CreateTenant(ctx context.Context, name, slug string) (store.Tenant, error) {
	return f.createTenantFn(ctx, name, slug)
}

func (f *fakeAdminRepo) SetTenantActive(ctx context.Context, tenantID uuid.UUID, isActive bool) (store.Tenant, error) {
	return f.setActiveFn(ctx, tenantID, isActive)
}

func (f *fakeAdminRepo) CreateTenantAPIKey(ctx context.Context, tenantID uuid.UUID, name, keyPrefix, keyHash string) (store.TenantAPIKey, error) {
	return f.createKeyFn(ctx, tenantID, name, keyPrefix, keyHash)
}

func (f *fakeAdminRepo) RevokeTenantAPIKey(ctx context.Context, tenantID, keyID uuid.UUID) error {
	return f.revokeKeyFn(ctx, tenantID, keyID)
}

const testAdminKey = "secret-admin-key"

func newAdminRequest(method, path, body, authHeader string) *http.Request {
	req := httptest.NewRequest(method, path, strings.NewReader(body))
	if body != "" {
		req.Header.Set("Content-Type", "application/json")
	}
	if authHeader != "" {
		req.Header.Set("Authorization", authHeader)
	}
	return req
}

func TestAdminReturns503WhenAdminKeyIsUnconfigured(t *testing.T) {
	handler := NewHandler(&fakeAdminRepo{}, "   ")
	rec := httptest.NewRecorder()

	handler.ServeHTTP(rec, newAdminRequest(http.MethodPost, "/admin/tenants", `{"name":"Acme","slug":"acme"}`, "Bearer anything"))

	require.Equal(t, http.StatusServiceUnavailable, rec.Code)
	require.JSONEq(t, `{"error":"service_unavailable"}`, rec.Body.String())
}

func TestAdminRejectsMissingOrInvalidBearerToken(t *testing.T) {
	handler := NewHandler(&fakeAdminRepo{}, testAdminKey)

	for _, header := range []string{"", "Basic abc", "Bearer wrong-key", "Bearer"} {
		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, newAdminRequest(http.MethodPost, "/admin/tenants", `{"name":"Acme","slug":"acme"}`, header))
		require.Equal(t, http.StatusUnauthorized, rec.Code)
		require.JSONEq(t, `{"error":"unauthorized"}`, rec.Body.String())
		require.NotContains(t, rec.Body.String(), testAdminKey)
	}
}

func TestCreateTenantEndpoint(t *testing.T) {
	tenantID := uuid.New()
	createdAt := time.Date(2026, 11, 1, 12, 0, 0, 0, time.UTC)

	t.Run("creates tenant and returns 201", func(t *testing.T) {
		repo := &fakeAdminRepo{
			createTenantFn: func(_ context.Context, name, slug string) (store.Tenant, error) {
				require.Equal(t, "Acme Corp", name)
				require.Equal(t, "acme-1", slug)
				return store.Tenant{
					ID:        tenantID,
					Name:      name,
					Slug:      slug,
					IsActive:  true,
					CreatedAt: createdAt,
				}, nil
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPost, "/admin/tenants", `{"name":"  Acme Corp  ","slug":" acme-1 "}`, "Bearer "+testAdminKey),
		)

		require.Equal(t, http.StatusCreated, rec.Code)
		require.JSONEq(t, `{
			"id":"`+tenantID.String()+`",
			"name":"Acme Corp",
			"slug":"acme-1",
			"is_active":true,
			"created_at":"2026-11-01T12:00:00Z"
		}`, rec.Body.String())
	})

	t.Run("rejects invalid payloads with 400", func(t *testing.T) {
		invalidBodies := []string{
			`{"name":"","slug":"acme"}`,
			`{"name":"` + strings.Repeat("a", 121) + `","slug":"acme"}`,
			`{"name":"Acme","slug":""}`,
			`{"name":"Acme","slug":"Acme_Corp"}`,
			`{"name":"Acme","slug":"-bad"}`,
			`{"name":"Acme","slug":"bad-"}`,
			`{"name":"Acme","slug":"bad--slug"}`,
			`{"name":"Acme","slug":"` + strings.Repeat("a", 65) + `"}`,
			`{"name":"Acme","slug":"acme","extra":true}`,
			`{"name":"Acme","slug":"acme"}{"extra":1}`,
			`{"name":"` + strings.Repeat("a", 17*1024) + `","slug":"acme"}`,
		}
		for _, body := range invalidBodies {
			rec := httptest.NewRecorder()
			NewHandler(&fakeAdminRepo{}, testAdminKey).ServeHTTP(
				rec,
				newAdminRequest(http.MethodPost, "/admin/tenants", body, "Bearer "+testAdminKey),
			)
			require.Equal(t, http.StatusBadRequest, rec.Code)
			require.JSONEq(t, `{"error":"bad_request"}`, rec.Body.String())
		}
	})

	t.Run("maps conflict and store errors", func(t *testing.T) {
		repo := &fakeAdminRepo{
			createTenantFn: func(_ context.Context, _, _ string) (store.Tenant, error) {
				return store.Tenant{}, store.ErrTenantConflict
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPost, "/admin/tenants", `{"name":"Acme","slug":"acme"}`, "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusConflict, rec.Code)
		require.JSONEq(t, `{"error":"tenant_conflict"}`, rec.Body.String())
	})
}

func TestPatchTenantEndpoint(t *testing.T) {
	tenantID := uuid.New()
	createdAt := time.Date(2026, 11, 1, 12, 0, 0, 0, time.UTC)

	t.Run("updates is_active to false and returns 200", func(t *testing.T) {
		repo := &fakeAdminRepo{
			setActiveFn: func(_ context.Context, id uuid.UUID, isActive bool) (store.Tenant, error) {
				require.Equal(t, tenantID, id)
				require.False(t, isActive)
				return store.Tenant{
					ID:        tenantID,
					Name:      "Acme",
					Slug:      "acme",
					IsActive:  false,
					CreatedAt: createdAt,
				}, nil
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPatch, "/admin/tenants/"+tenantID.String(), `{"is_active":false}`, "Bearer "+testAdminKey),
		)

		require.Equal(t, http.StatusOK, rec.Code)
		require.JSONEq(t, `{
			"id":"`+tenantID.String()+`",
			"name":"Acme",
			"slug":"acme",
			"is_active":false,
			"created_at":"2026-11-01T12:00:00Z"
		}`, rec.Body.String())
	})

	t.Run("rejects missing is_active or invalid UUID", func(t *testing.T) {
		rec := httptest.NewRecorder()
		NewHandler(&fakeAdminRepo{}, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPatch, "/admin/tenants/"+tenantID.String(), `{}`, "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusBadRequest, rec.Code)

		rec = httptest.NewRecorder()
		NewHandler(&fakeAdminRepo{}, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPatch, "/admin/tenants/not-a-uuid", `{"is_active":true}`, "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusBadRequest, rec.Code)
	})

	t.Run("maps missing tenant to 404", func(t *testing.T) {
		repo := &fakeAdminRepo{
			setActiveFn: func(_ context.Context, _ uuid.UUID, _ bool) (store.Tenant, error) {
				return store.Tenant{}, store.ErrTenantNotFound
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPatch, "/admin/tenants/"+tenantID.String(), `{"is_active":false}`, "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusNotFound, rec.Code)
		require.JSONEq(t, `{"error":"tenant_not_found"}`, rec.Body.String())
	})
}

func TestCreateTenantAPIKeyEndpoint(t *testing.T) {
	tenantID := uuid.New()
	keyID := uuid.New()
	createdAt := time.Date(2026, 11, 1, 12, 1, 0, 0, time.UTC)

	t.Run("issues key, stores hash only, and returns plaintext once", func(t *testing.T) {
		var savedHash, savedPrefix string
		repo := &fakeAdminRepo{
			createKeyFn: func(_ context.Context, gotTenantID uuid.UUID, name, keyPrefix, keyHash string) (store.TenantAPIKey, error) {
				require.Equal(t, tenantID, gotTenantID)
				require.Equal(t, "default", name)
				savedPrefix = keyPrefix
				savedHash = keyHash
				return store.TenantAPIKey{
					ID:        keyID,
					TenantID:  gotTenantID,
					Name:      name,
					KeyPrefix: keyPrefix,
					KeyHash:   keyHash,
					CreatedAt: createdAt,
				}, nil
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPost, "/admin/tenants/"+tenantID.String()+"/keys", `{"name":" default "}`, "Bearer "+testAdminKey),
		)

		require.Equal(t, http.StatusCreated, rec.Code)
		var resp map[string]any
		require.NoError(t, json.Unmarshal(rec.Body.Bytes(), &resp))
		rawKey, ok := resp["api_key"].(string)
		require.True(t, ok)
		require.Len(t, rawKey, 68)
		require.Equal(t, rawKey[:12], savedPrefix)
		computedHash, err := auth.HashAPIKey(rawKey)
		require.NoError(t, err)
		require.Equal(t, computedHash, savedHash)
		require.Equal(t, keyID.String(), resp["id"])
		require.Equal(t, tenantID.String(), resp["tenant_id"])
		require.Equal(t, "default", resp["name"])
		require.Equal(t, savedPrefix, resp["key_prefix"])
	})

	t.Run("maps missing tenant to 404", func(t *testing.T) {
		repo := &fakeAdminRepo{
			createKeyFn: func(_ context.Context, _ uuid.UUID, _, _, _ string) (store.TenantAPIKey, error) {
				return store.TenantAPIKey{}, store.ErrTenantNotFound
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodPost, "/admin/tenants/"+tenantID.String()+"/keys", `{"name":"default"}`, "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusNotFound, rec.Code)
		require.JSONEq(t, `{"error":"tenant_not_found"}`, rec.Body.String())
	})
}

func TestRevokeTenantAPIKeyEndpoint(t *testing.T) {
	tenantID := uuid.New()
	keyID := uuid.New()

	t.Run("revokes key and returns 204", func(t *testing.T) {
		repo := &fakeAdminRepo{
			revokeKeyFn: func(_ context.Context, gotTenantID, gotKeyID uuid.UUID) error {
				require.Equal(t, tenantID, gotTenantID)
				require.Equal(t, keyID, gotKeyID)
				return nil
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodDelete, "/admin/tenants/"+tenantID.String()+"/keys/"+keyID.String(), "", "Bearer "+testAdminKey),
		)

		require.Equal(t, http.StatusNoContent, rec.Code)
		require.Empty(t, rec.Body.String())
	})

	t.Run("rejects invalid UUIDs with 400", func(t *testing.T) {
		rec := httptest.NewRecorder()
		NewHandler(&fakeAdminRepo{}, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodDelete, "/admin/tenants/bad/keys/"+keyID.String(), "", "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusBadRequest, rec.Code)

		rec = httptest.NewRecorder()
		NewHandler(&fakeAdminRepo{}, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodDelete, "/admin/tenants/"+tenantID.String()+"/keys/bad", "", "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusBadRequest, rec.Code)
	})

	t.Run("maps missing key to 404 and unexpected error to 503", func(t *testing.T) {
		repo := &fakeAdminRepo{
			revokeKeyFn: func(_ context.Context, _, _ uuid.UUID) error {
				return store.ErrAPIKeyNotFound
			},
		}
		rec := httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodDelete, "/admin/tenants/"+tenantID.String()+"/keys/"+keyID.String(), "", "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusNotFound, rec.Code)
		require.JSONEq(t, `{"error":"key_not_found"}`, rec.Body.String())

		repo.revokeKeyFn = func(_ context.Context, _, _ uuid.UUID) error {
			return errors.New("db error")
		}
		rec = httptest.NewRecorder()
		NewHandler(repo, testAdminKey).ServeHTTP(
			rec,
			newAdminRequest(http.MethodDelete, "/admin/tenants/"+tenantID.String()+"/keys/"+keyID.String(), "", "Bearer "+testAdminKey),
		)
		require.Equal(t, http.StatusServiceUnavailable, rec.Code)
		require.JSONEq(t, `{"error":"service_unavailable"}`, rec.Body.String())
	})
}

func TestRequireAdmin(t *testing.T) {
	t.Run("returns 503 when admin key is empty", func(t *testing.T) {
		called := false
		handler := RequireAdmin("   ", http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			called = true
			w.WriteHeader(http.StatusOK)
		}))

		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, newAdminRequest(http.MethodGet, "/metrics", "", "Bearer "+testAdminKey))

		require.False(t, called)
		require.Equal(t, http.StatusServiceUnavailable, rec.Code)
		require.JSONEq(t, `{"error":"service_unavailable"}`, rec.Body.String())
	})

	t.Run("returns 401 when token is missing or wrong", func(t *testing.T) {
		called := false
		handler := RequireAdmin(testAdminKey, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			called = true
			w.WriteHeader(http.StatusOK)
		}))

		for _, authHeader := range []string{"", "Basic abc", "Bearer wrong-key"} {
			rec := httptest.NewRecorder()
			handler.ServeHTTP(rec, newAdminRequest(http.MethodGet, "/metrics", "", authHeader))

			require.False(t, called)
			require.Equal(t, http.StatusUnauthorized, rec.Code)
			require.JSONEq(t, `{"error":"unauthorized"}`, rec.Body.String())
		}
	})

	t.Run("delegates when bearer token matches", func(t *testing.T) {
		called := false
		handler := RequireAdmin(testAdminKey, http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
			called = true
			w.WriteHeader(http.StatusOK)
		}))

		rec := httptest.NewRecorder()
		handler.ServeHTTP(rec, newAdminRequest(http.MethodGet, "/metrics", "", "Bearer "+testAdminKey))

		require.True(t, called)
		require.Equal(t, http.StatusOK, rec.Code)
	})
}
