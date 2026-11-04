package store

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn" // For handling PostgreSQL-specific errors
	"github.com/jackc/pgx/v5/pgxpool"
)

type PostgresRepository struct {
	pool *pgxpool.Pool
}

const maxErrorMessageLength = 1024

// Ensure PostgresRepository implements the required interfaces
var _ Repository = (*PostgresRepository)(nil)
var _ OutboxRepository = (*PostgresRepository)(nil)
var _ TenantAuthenticator = (*PostgresRepository)(nil)
var _ TenantAdminRepository = (*PostgresRepository)(nil)

// NewPostgresRepository creates a new PostgresRepository with a connection pool to the PostgreSQL database.
func NewPostgresRepository(ctx context.Context, databaseURL string) (*PostgresRepository, error) {
	if strings.TrimSpace(databaseURL) == "" {
		return nil, errors.New("database URL is required")
	}

	pool, err := pgxpool.New(ctx, databaseURL)
	if err != nil {
		return nil, fmt.Errorf("create PostgreSQL pool: %w", err)
	}
	if err := pool.Ping(ctx); err != nil {
		pool.Close()
		return nil, fmt.Errorf("ping PostgreSQL: %w", err)
	}

	return &PostgresRepository{pool: pool}, nil
}

func (r *PostgresRepository) Ping(ctx context.Context) error {
	return r.pool.Ping(ctx)
}

func (r *PostgresRepository) Close() {
	if r != nil && r.pool != nil {
		r.pool.Close()
	}
}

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

func (r *PostgresRepository) CreateDocumentTaskAndOutbox(ctx context.Context, document Document, task Task, event OutboxEvent) error {
	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return fmt.Errorf("begin document/task/outbox transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	_, err = tx.Exec(ctx, `
		INSERT INTO documents (
			id, tenant_id, original_filename, content_type, size_bytes,
			checksum_sha256, storage_path, status
		) VALUES ($1, $2, $3, $4, $5, NULLIF($6, ''), $7, $8)`,
		document.ID,
		document.TenantID,
		document.OriginalFilename,
		document.ContentType,
		document.SizeBytes,
		document.ChecksumSHA256,
		document.StoragePath,
		document.Status,
	)
	if err != nil {
		return fmt.Errorf("insert document: %w", err)
	}

	_, err = tx.Exec(ctx, `
		INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts, queued_at)
		VALUES ($1, $2, $3, $4, $5, $6, CASE WHEN $5 = 'queued' THEN NOW() ELSE NULL END)`,
		task.ID,
		task.TenantID,
		task.DocumentID,
		task.TaskType,
		task.Status,
		task.Attempts,
	)
	if err != nil {
		return fmt.Errorf("insert task: %w", err)
	}

	_, err = tx.Exec(ctx, `
		INSERT INTO outbox_events (id, task_id, event_type, payload, status, attempts)
		VALUES ($1, $2, $3, $4, 'pending', 0)`,
		event.ID,
		event.TaskID,
		event.EventType,
		event.Payload,
	)
	if err != nil {
		return fmt.Errorf("insert outbox event: %w", err)
	}

	if err := tx.Commit(ctx); err != nil {
		return fmt.Errorf("commit document/task/outbox transaction: %w", err)
	}
	return nil
}

func (r *PostgresRepository) ClaimOutboxEvents(ctx context.Context, now time.Time, lease time.Duration, limit int) ([]OutboxMessage, error) {
	if limit <= 0 {
		return []OutboxMessage{}, nil
	}

	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return nil, fmt.Errorf("begin outbox claim transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	rows, err := tx.Query(ctx, `
		SELECT id, task_id, event_type, payload, attempts
		FROM outbox_events
		WHERE (status = 'pending' AND available_at <= $1)
		   OR (status = 'processing' AND locked_until <= $1)
		ORDER BY created_at, id
		FOR UPDATE SKIP LOCKED
		LIMIT $2`, now, limit)
	if err != nil {
		return nil, fmt.Errorf("select claimable outbox events: %w", err)
	}

	claimed := make([]OutboxMessage, 0, limit)
	for rows.Next() {
		var message OutboxMessage
		if err := rows.Scan(&message.ID, &message.TaskID, &message.EventType, &message.Payload, &message.Attempts); err != nil {
			rows.Close()
			return nil, fmt.Errorf("scan claimable outbox event: %w", err)
		}
		claimed = append(claimed, message)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return nil, fmt.Errorf("read claimable outbox events: %w", err)
	}
	rows.Close()

	for i := range claimed {
		if err := tx.QueryRow(ctx, `
			UPDATE outbox_events
			SET status = 'processing',
			    attempts = attempts + 1,
			    locked_until = $2
			WHERE id = $3
			RETURNING attempts`, now, now.Add(lease), claimed[i].ID).Scan(&claimed[i].Attempts); err != nil {
			return nil, fmt.Errorf("claim outbox event %s: %w", claimed[i].ID, err)
		}
	}

	if err := tx.Commit(ctx); err != nil {
		return nil, fmt.Errorf("commit outbox claim transaction: %w", err)
	}
	return claimed, nil
}

func (r *PostgresRepository) MarkOutboxPublished(ctx context.Context, eventID uuid.UUID, publishedAt time.Time) error {
	result, err := r.pool.Exec(ctx, `
		UPDATE outbox_events
		SET status = 'published', published_at = $2, locked_until = NULL, last_error = NULL
		WHERE id = $1 AND status = 'processing'`, eventID, publishedAt)
	if err != nil {
		return fmt.Errorf("mark outbox event %s published: %w", eventID, err)
	}
	if result.RowsAffected() != 1 {
		return fmt.Errorf("outbox event %s is not processing", eventID)
	}
	return nil
}

func (r *PostgresRepository) RescheduleOutboxEvent(ctx context.Context, eventID uuid.UUID, availableAt time.Time, lastError string) error {
	result, err := r.pool.Exec(ctx, `
		UPDATE outbox_events
		SET status = 'pending', available_at = $2, locked_until = NULL, last_error = $3
		WHERE id = $1 AND status = 'processing'`, eventID, availableAt, boundErrorMessage(lastError))
	if err != nil {
		return fmt.Errorf("reschedule outbox event %s: %w", eventID, err)
	}
	if result.RowsAffected() != 1 {
		return fmt.Errorf("outbox event %s is not processing", eventID)
	}
	return nil
}

func boundErrorMessage(message string) string {
	runes := []rune(message)
	if len(runes) <= maxErrorMessageLength {
		return message
	}
	return string(runes[:maxErrorMessageLength])
}
