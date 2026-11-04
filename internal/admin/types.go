package admin

import "time"

type createTenantRequest struct {
	Name string `json:"name"`
	Slug string `json:"slug"` // Slug is a unique identifier for the tenant, used in URLs and API keys.
}

type patchTenantRequest struct {
	IsActive *bool `json:"is_active"`
}

type createKeyRequest struct {
	Name string `json:"name"`
}

type tenantResponse struct {
	ID        string    `json:"id"`
	Name      string    `json:"name"`
	Slug      string    `json:"slug"`
	IsActive  bool      `json:"is_active"`
	CreatedAt time.Time `json:"created_at"`
}

type createdKeyResponse struct {
	ID        string    `json:"id"`
	TenantID  string    `json:"tenant_id"`
	Name      string    `json:"name"`
	KeyPrefix string    `json:"key_prefix"` // KeyPrefix is the prefix of the API key, used to identify the key without exposing the full key.
	APIKey    string    `json:"api_key"`
	CreatedAt time.Time `json:"created_at"`
}
