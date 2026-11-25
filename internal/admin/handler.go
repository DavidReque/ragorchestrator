package admin

import (
	"crypto/sha256"
	"crypto/subtle"
	"errors"
	"net/http"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/httpjson"
	"ragorchestrator/internal/store"
)

const (
	maxNameRunes = 120
	maxSlugLen   = 64
)

var slugPattern = regexp.MustCompile(`^[a-z0-9]+(?:-[a-z0-9]+)*$`) // matches lowercase alphanumeric strings with optional hyphens, but not starting or ending with a hyphen

// NewHandler creates a new HTTP handler for the admin API, which includes endpoints for managing tenants and their API keys. It requires a TenantAdminRepository for data access and an admin API key for authentication.
func NewHandler(repo store.TenantAdminRepository, adminAPIKey string) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /admin/tenants", func(w http.ResponseWriter, r *http.Request) {
		handleCreateTenant(w, r, repo)
	})
	mux.HandleFunc("PATCH /admin/tenants/{tenant_id}", func(w http.ResponseWriter, r *http.Request) {
		handlePatchTenant(w, r, repo)
	})
	mux.HandleFunc("POST /admin/tenants/{tenant_id}/keys", func(w http.ResponseWriter, r *http.Request) {
		handleCreateTenantKey(w, r, repo)
	})
	mux.HandleFunc("DELETE /admin/tenants/{tenant_id}/keys/{key_id}", func(w http.ResponseWriter, r *http.Request) {
		handleRevokeTenantKey(w, r, repo)
	})

	return RequireAdmin(adminAPIKey, mux)
}

// RequireAdmin protects next with constant-time bearer token verification against adminAPIKey.
func RequireAdmin(adminAPIKey string, next http.Handler) http.Handler {
	trimmedKey := strings.TrimSpace(adminAPIKey)
	expectedDigest := sha256.Sum256([]byte(trimmedKey))

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if trimmedKey == "" {
			httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
			return
		}
		token, ok := auth.ExtractBearerToken(r.Header.Get("Authorization"))
		if !ok {
			httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
			return
		}
		providedDigest := sha256.Sum256([]byte(token))
		if subtle.ConstantTimeCompare(expectedDigest[:], providedDigest[:]) != 1 {
			httpjson.WriteError(w, http.StatusUnauthorized, "unauthorized")
			return
		}
		next.ServeHTTP(w, r)
	})
}

func handleCreateTenant(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	var req createTenantRequest
	if !httpjson.DecodeStrict(w, r, httpjson.DefaultMaxBodyBytes, &req) {
		return
	}
	name := strings.TrimSpace(req.Name)
	slug := strings.TrimSpace(req.Slug)
	nameLen := utf8.RuneCountInString(name)
	if nameLen < 1 || nameLen > maxNameRunes || len(slug) < 1 || len(slug) > maxSlugLen || !slugPattern.MatchString(slug) {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	tenant, err := repo.CreateTenant(r.Context(), name, slug)
	if err != nil {
		if errors.Is(err, store.ErrTenantConflict) {
			httpjson.WriteError(w, http.StatusConflict, "tenant_conflict")
			return
		}
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	httpjson.Write(w, http.StatusCreated, toTenantResponse(tenant))
}

func handlePatchTenant(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	tenantID, err := uuid.Parse(strings.TrimSpace(r.PathValue("tenant_id")))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	var req patchTenantRequest
	if !httpjson.DecodeStrict(w, r, httpjson.DefaultMaxBodyBytes, &req) {
		return
	}
	if req.IsActive == nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	tenant, err := repo.SetTenantActive(r.Context(), tenantID, *req.IsActive)
	if err != nil {
		if errors.Is(err, store.ErrTenantNotFound) {
			httpjson.WriteError(w, http.StatusNotFound, "tenant_not_found")
			return
		}
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	httpjson.Write(w, http.StatusOK, toTenantResponse(tenant))
}

func handleCreateTenantKey(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	tenantID, err := uuid.Parse(strings.TrimSpace(r.PathValue("tenant_id")))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	var req createKeyRequest
	if !httpjson.DecodeStrict(w, r, httpjson.DefaultMaxBodyBytes, &req) {
		return
	}
	name := strings.TrimSpace(req.Name)
	nameLen := utf8.RuneCountInString(name)
	if nameLen < 1 || nameLen > maxNameRunes {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	rawKey, keyPrefix, keyHash, err := auth.GenerateAPIKey()
	if err != nil {
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	created, err := repo.CreateTenantAPIKey(r.Context(), tenantID, name, keyPrefix, keyHash)
	if err != nil {
		if errors.Is(err, store.ErrTenantNotFound) {
			httpjson.WriteError(w, http.StatusNotFound, "tenant_not_found")
			return
		}
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	httpjson.Write(w, http.StatusCreated, createdKeyResponse{
		ID:        created.ID.String(),
		TenantID:  created.TenantID.String(),
		Name:      created.Name,
		KeyPrefix: created.KeyPrefix,
		APIKey:    rawKey,
		CreatedAt: created.CreatedAt.UTC(),
	})
}

func handleRevokeTenantKey(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	tenantID, err := uuid.Parse(strings.TrimSpace(r.PathValue("tenant_id")))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}
	keyID, err := uuid.Parse(strings.TrimSpace(r.PathValue("key_id")))
	if err != nil {
		httpjson.WriteError(w, http.StatusBadRequest, "bad_request")
		return
	}

	if err := repo.RevokeTenantAPIKey(r.Context(), tenantID, keyID); err != nil {
		if errors.Is(err, store.ErrAPIKeyNotFound) {
			httpjson.WriteError(w, http.StatusNotFound, "key_not_found")
			return
		}
		httpjson.WriteError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	w.WriteHeader(http.StatusNoContent)
}

func toTenantResponse(tenant store.Tenant) tenantResponse {
	return tenantResponse{
		ID:        tenant.ID.String(),
		Name:      tenant.Name,
		Slug:      tenant.Slug,
		IsActive:  tenant.IsActive,
		CreatedAt: tenant.CreatedAt.UTC().Truncate(time.Second),
	}
}
