package admin

import (
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"

	"ragorchestrator/internal/auth"
	"ragorchestrator/internal/store"
)

const (
	maxAdminBodyBytes = 16 * 1024
	maxNameRunes      = 120
	maxSlugLen        = 64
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
			writeError(w, http.StatusServiceUnavailable, "service_unavailable")
			return
		}
		token, ok := extractBearerToken(r.Header.Get("Authorization"))
		if !ok {
			writeError(w, http.StatusUnauthorized, "unauthorized")
			return
		}
		providedDigest := sha256.Sum256([]byte(token))
		if subtle.ConstantTimeCompare(expectedDigest[:], providedDigest[:]) != 1 {
			writeError(w, http.StatusUnauthorized, "unauthorized")
			return
		}
		next.ServeHTTP(w, r)
	})
}

func handleCreateTenant(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	var req createTenantRequest
	if !decodeStrictJSON(w, r, &req) {
		return
	}
	name := strings.TrimSpace(req.Name)
	slug := strings.TrimSpace(req.Slug)
	nameLen := utf8.RuneCountInString(name)
	if nameLen < 1 || nameLen > maxNameRunes || len(slug) < 1 || len(slug) > maxSlugLen || !slugPattern.MatchString(slug) {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	tenant, err := repo.CreateTenant(r.Context(), name, slug)
	if err != nil {
		if errors.Is(err, store.ErrTenantConflict) {
			writeError(w, http.StatusConflict, "tenant_conflict")
			return
		}
		writeError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	writeJSON(w, http.StatusCreated, toTenantResponse(tenant))
}

func handlePatchTenant(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	tenantID, err := uuid.Parse(strings.TrimSpace(r.PathValue("tenant_id")))
	if err != nil {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	var req patchTenantRequest
	if !decodeStrictJSON(w, r, &req) {
		return
	}
	if req.IsActive == nil {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	tenant, err := repo.SetTenantActive(r.Context(), tenantID, *req.IsActive)
	if err != nil {
		if errors.Is(err, store.ErrTenantNotFound) {
			writeError(w, http.StatusNotFound, "tenant_not_found")
			return
		}
		writeError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	writeJSON(w, http.StatusOK, toTenantResponse(tenant))
}

func handleCreateTenantKey(w http.ResponseWriter, r *http.Request, repo store.TenantAdminRepository) {
	tenantID, err := uuid.Parse(strings.TrimSpace(r.PathValue("tenant_id")))
	if err != nil {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	var req createKeyRequest
	if !decodeStrictJSON(w, r, &req) {
		return
	}
	name := strings.TrimSpace(req.Name)
	nameLen := utf8.RuneCountInString(name)
	if nameLen < 1 || nameLen > maxNameRunes {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	rawKey, keyPrefix, keyHash, err := auth.GenerateAPIKey()
	if err != nil {
		writeError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	created, err := repo.CreateTenantAPIKey(r.Context(), tenantID, name, keyPrefix, keyHash)
	if err != nil {
		if errors.Is(err, store.ErrTenantNotFound) {
			writeError(w, http.StatusNotFound, "tenant_not_found")
			return
		}
		writeError(w, http.StatusServiceUnavailable, "service_unavailable")
		return
	}

	writeJSON(w, http.StatusCreated, createdKeyResponse{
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
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}
	keyID, err := uuid.Parse(strings.TrimSpace(r.PathValue("key_id")))
	if err != nil {
		writeError(w, http.StatusBadRequest, "bad_request")
		return
	}

	if err := repo.RevokeTenantAPIKey(r.Context(), tenantID, keyID); err != nil {
		if errors.Is(err, store.ErrAPIKeyNotFound) {
			writeError(w, http.StatusNotFound, "key_not_found")
			return
		}
		writeError(w, http.StatusServiceUnavailable, "service_unavailable")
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

func decodeStrictJSON(w http.ResponseWriter, r *http.Request, target any) bool {
	r.Body = http.MaxBytesReader(w, r.Body, maxAdminBodyBytes)
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(target); err != nil {
		writeError(w, http.StatusBadRequest, "bad_request")
		return false
	}
	if err := decoder.Decode(&struct{}{}); !errors.Is(err, io.EOF) {
		writeError(w, http.StatusBadRequest, "bad_request")
		return false
	}
	return true
}

func extractBearerToken(header string) (string, bool) {
	parts := strings.Fields(header)
	if len(parts) != 2 || !strings.EqualFold(parts[0], "Bearer") {
		return "", false
	}
	return parts[1], true
}

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"error": message})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}
