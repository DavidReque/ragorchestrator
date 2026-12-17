package store

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

// TenantIsActive checks if a tenant is active in the database by querying the "tenants" table for the given tenant ID. It returns true if the tenant is active, false if not, and an error if there was an issue with the query.
func (r *PostgresRepository) TenantIsActive(ctx context.Context, tenantID uuid.UUID) (bool, error) {
	var active bool
	err := r.pool.QueryRow(ctx,
		`SELECT is_active FROM tenants WHERE id = $1`, tenantID).
		Scan(&active)
	if errors.Is(err, pgx.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, fmt.Errorf("query tenant activity: %w", err)
	}
	return active, nil
}

func (r *PostgresRepository) CreateTenant(ctx context.Context, name, slug string) (Tenant, error) {
	var tenant Tenant
	err := r.pool.QueryRow(ctx, `
		INSERT INTO tenants (name, slug)
		VALUES ($1, $2)
		RETURNING id, name, slug, is_active, created_at`,
		name, slug,
	).Scan(&tenant.ID, &tenant.Name, &tenant.Slug, &tenant.IsActive, &tenant.CreatedAt)
	if err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23505" {
			return Tenant{}, ErrTenantConflict
		}
		return Tenant{}, fmt.Errorf("insert tenant: %w", err)
	}
	return tenant, nil
}

func (r *PostgresRepository) SetTenantActive(ctx context.Context, tenantID uuid.UUID, isActive bool) (Tenant, error) {
	var tenant Tenant
	err := r.pool.QueryRow(ctx, `
		UPDATE tenants
		SET is_active = $2, updated_at = NOW()
		WHERE id = $1
		RETURNING id, name, slug, is_active, created_at`,
		tenantID, isActive,
	).Scan(&tenant.ID, &tenant.Name, &tenant.Slug, &tenant.IsActive, &tenant.CreatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return Tenant{}, ErrTenantNotFound
	}
	if err != nil {
		return Tenant{}, fmt.Errorf("update tenant active state: %w", err)
	}
	return tenant, nil
}

func (r *PostgresRepository) CreateTenantAPIKey(ctx context.Context, tenantID uuid.UUID, name, keyPrefix, keyHash string) (TenantAPIKey, error) {
	var apiKey TenantAPIKey
	err := r.pool.QueryRow(ctx, `
		INSERT INTO tenant_api_keys (tenant_id, name, key_prefix, key_hash)
		VALUES ($1, $2, $3, $4)
		RETURNING id, tenant_id, name, key_prefix, key_hash, created_at, revoked_at`,
		tenantID, name, keyPrefix, keyHash,
	).Scan(&apiKey.ID, &apiKey.TenantID, &apiKey.Name, &apiKey.KeyPrefix, &apiKey.KeyHash, &apiKey.CreatedAt, &apiKey.RevokedAt)
	if err != nil {
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23503" {
			return TenantAPIKey{}, ErrTenantNotFound
		}
		return TenantAPIKey{}, fmt.Errorf("insert tenant api key: %w", err)
	}
	return apiKey, nil
}

func (r *PostgresRepository) RevokeTenantAPIKey(ctx context.Context, tenantID, keyID uuid.UUID) error {
	result, err := r.pool.Exec(ctx, `
		UPDATE tenant_api_keys
		SET revoked_at = COALESCE(revoked_at, NOW())
		WHERE id = $1 AND tenant_id = $2`,
		keyID, tenantID,
	)
	if err != nil {
		return fmt.Errorf("revoke tenant api key: %w", err)
	}
	if result.RowsAffected() == 0 {
		return ErrAPIKeyNotFound
	}
	return nil
}

func (r *PostgresRepository) AuthenticateTenantKey(ctx context.Context, keyHash string) (Tenant, error) {
	var tenant Tenant
	var revokedAt *time.Time
	err := r.pool.QueryRow(ctx, `
		SELECT t.id, t.name, t.slug, t.is_active, t.created_at, k.revoked_at
		FROM tenant_api_keys k
		JOIN tenants t ON t.id = k.tenant_id
		WHERE k.key_hash = $1`,
		keyHash,
	).Scan(&tenant.ID, &tenant.Name, &tenant.Slug, &tenant.IsActive, &tenant.CreatedAt, &revokedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return Tenant{}, ErrInvalidAPIKey
	}
	if err != nil {
		return Tenant{}, fmt.Errorf("authenticate tenant key: %w", err)
	}
	if revokedAt != nil {
		return Tenant{}, ErrInvalidAPIKey
	}
	if !tenant.IsActive {
		return Tenant{}, ErrInactiveTenant
	}
	return tenant, nil
}

// IncrementRateLimitWindow atomically counts one request for tenantID and bucket in the window starting at windowStart and returns the count for the current window. A newer windowStart resets the counter; an older one (replica clock skew) counts in the stored, newer window.
func (r *PostgresRepository) IncrementRateLimitWindow(ctx context.Context, tenantID uuid.UUID, bucket string, windowStart time.Time) (int, error) {
	var count int
	err := r.pool.QueryRow(ctx, `
		INSERT INTO tenant_rate_limits (tenant_id, bucket, window_start, request_count)
		VALUES ($1, $2, $3, 1)
		ON CONFLICT (tenant_id, bucket) DO UPDATE SET
			request_count = CASE
				WHEN EXCLUDED.window_start > tenant_rate_limits.window_start THEN 1
				ELSE tenant_rate_limits.request_count + 1
			END,
			window_start = GREATEST(tenant_rate_limits.window_start, EXCLUDED.window_start)
		RETURNING request_count`,
		tenantID, bucket, windowStart,
	).Scan(&count)
	if err != nil {
		return 0, fmt.Errorf("increment rate limit window: %w", err)
	}
	return count, nil
}
