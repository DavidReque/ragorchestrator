package store

import (
	"context"
	"encoding/json"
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

const (
	maxErrorMessageLength            = 1024
	documentsTenantChecksumUniqueIdx = "documents_tenant_checksum_unique_idx"
)

const upsertOutboxEventSQL = `
INSERT INTO outbox_events (id, task_id, event_type, payload, status, attempts, available_at, locked_until, last_error, published_at)
VALUES ($1, $2, $3, $4, 'pending', 0, NOW(), NULL, NULL, NULL)
ON CONFLICT (task_id, event_type) DO UPDATE
SET payload = EXCLUDED.payload,
    status = 'pending',
    attempts = 0,
    available_at = NOW(),
    locked_until = NULL,
    last_error = NULL,
    published_at = NULL
`

type documentProcessPayload struct {
	EventType   string    `json:"event_type"`
	Version     int       `json:"version"`
	TaskID      uuid.UUID `json:"task_id"`
	DocumentID  uuid.UUID `json:"document_id"`
	TenantID    uuid.UUID `json:"tenant_id"`
	StoragePath string    `json:"storage_path"`
}

type documentChunkPayload struct {
	EventType  string    `json:"event_type"`
	Version    int       `json:"version"`
	TaskID     uuid.UUID `json:"task_id"`
	DocumentID uuid.UUID `json:"document_id"`
	TenantID   uuid.UUID `json:"tenant_id"`
}

type documentEmbedPayload struct {
	EventType  string    `json:"event_type"`
	Version    int       `json:"version"`
	TaskID     uuid.UUID `json:"task_id"`
	DocumentID uuid.UUID `json:"document_id"`
	TenantID   uuid.UUID `json:"tenant_id"`
}

// Ensure PostgresRepository implements the required interfaces
var _ Repository = (*PostgresRepository)(nil)
var _ OutboxRepository = (*PostgresRepository)(nil)
var _ TenantAuthenticator = (*PostgresRepository)(nil)
var _ RateLimitCounter = (*PostgresRepository)(nil)
var _ TenantAdminRepository = (*PostgresRepository)(nil)
var _ DocumentRepository = (*PostgresRepository)(nil)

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
		// Check for unique constraint violation on (tenant_id, checksum_sha256)
		var pgErr *pgconn.PgError
		if errors.As(err, &pgErr) && pgErr.Code == "23505" && pgErr.ConstraintName == documentsTenantChecksumUniqueIdx {
			_ = tx.Rollback(ctx)
			var existingID uuid.UUID
			lookupErr := r.pool.QueryRow(ctx,
				`SELECT id FROM documents WHERE tenant_id = $1 AND checksum_sha256 = $2`,
				document.TenantID, document.ChecksumSHA256,
			).Scan(&existingID)
			if lookupErr == nil {
				return &DuplicateDocumentError{DocumentID: existingID}
			}
			if errors.Is(lookupErr, pgx.ErrNoRows) {
				return &DuplicateDocumentError{}
			}
			return fmt.Errorf("lookup duplicate document: %w", lookupErr)
		}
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

// FailStaleProcessingTasks identifies tasks that have been in the "processing" state for longer than the specified staleBefore time and marks them as "failed". It also updates the corresponding documents to "failed" if they are in a pending or processing state. The function returns the number of tasks that were marked as failed and any error encountered during the operation.
func (r *PostgresRepository) FailStaleProcessingTasks(ctx context.Context, staleBefore time.Time, now time.Time, limit int) (int, error) {
	if limit <= 0 {
		return 0, nil
	}

	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return 0, fmt.Errorf("begin fail stale tasks transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	rows, err := tx.Query(ctx, `
		SELECT id, document_id, task_type
		FROM tasks
		WHERE status = 'processing' AND updated_at <= $1
		ORDER BY updated_at, id
		FOR UPDATE SKIP LOCKED
		LIMIT $2`, staleBefore, limit)
	if err != nil {
		return 0, fmt.Errorf("select stale processing tasks: %w", err)
	}

	var taskIDs []uuid.UUID
	var parseDocIDs []uuid.UUID
	for rows.Next() {
		var id, documentID uuid.UUID
		var taskType string
		if err := rows.Scan(&id, &documentID, &taskType); err != nil {
			rows.Close()
			return 0, fmt.Errorf("scan stale processing task: %w", err)
		}
		taskIDs = append(taskIDs, id)
		if taskType == "document.parse" {
			parseDocIDs = append(parseDocIDs, documentID)
		}
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return 0, fmt.Errorf("read stale processing tasks: %w", err)
	}
	rows.Close()

	if len(taskIDs) == 0 {
		if err := tx.Commit(ctx); err != nil {
			return 0, fmt.Errorf("commit fail stale tasks transaction: %w", err)
		}
		return 0, nil
	}

	_, err = tx.Exec(ctx, `
		UPDATE tasks
		SET status = 'failed', error_message = $1, updated_at = $2
		WHERE id = ANY($3)`, StaleTaskErrorMessage, now, taskIDs)
	if err != nil {
		return 0, fmt.Errorf("update stale tasks to failed: %w", err)
	}

	if len(parseDocIDs) > 0 {
		_, err = tx.Exec(ctx, `
			UPDATE documents
			SET status = 'failed', error_message = $1, updated_at = $2
			WHERE id = ANY($3) AND status IN ('pending', 'processing')`, StaleTaskErrorMessage, now, parseDocIDs)
		if err != nil {
			return 0, fmt.Errorf("update stale parse documents to failed: %w", err)
		}
	}

	if err := tx.Commit(ctx); err != nil {
		return 0, fmt.Errorf("commit fail stale tasks transaction: %w", err)
	}
	return len(taskIDs), nil
}

// GetDocument retrieves a document's details, including its stages and pipeline status, from the database based on the provided tenant ID and document ID. It returns a DocumentDetail struct containing the document's information or an error if the document is not found or if there was an issue with the query.
func (r *PostgresRepository) GetDocument(ctx context.Context, tenantID, documentID uuid.UUID) (DocumentDetail, error) {
	var detail DocumentDetail
	var docError *string
	err := r.pool.QueryRow(ctx, `
		SELECT d.id, d.tenant_id, d.original_filename, d.content_type, d.size_bytes,
		       d.checksum_sha256, d.storage_path, d.status, d.error_message,
		       d.parser_version, d.processed_at,
		       d.created_at, d.updated_at,
		       (SELECT COUNT(*) FROM document_pages WHERE document_id = d.id) AS page_count,
		       (SELECT COUNT(*) FROM document_chunks WHERE document_id = d.id) AS chunk_count,
		       (SELECT COUNT(*) FROM document_embeddings WHERE document_id = d.id) AS embedding_count
		FROM documents d
		WHERE d.id = $1 AND d.tenant_id = $2`,
		documentID, tenantID,
	).Scan(
		&detail.ID, &detail.TenantID, &detail.OriginalFilename, &detail.ContentType,
		&detail.SizeBytes, &detail.ChecksumSHA256, &detail.StoragePath, &detail.Status,
		&docError, &detail.ParserVersion, &detail.ProcessedAt,
		&detail.CreatedAt, &detail.UpdatedAt,
		&detail.PageCount, &detail.ChunkCount, &detail.EmbeddingCount,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return DocumentDetail{}, ErrDocumentNotFound
	}
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("query document: %w", err)
	}

	stages := DefaultDocumentStages()
	rows, err := r.pool.Query(ctx, `
		SELECT id, task_type, status, attempts, error_message, updated_at
		FROM tasks
		WHERE document_id = $1 AND tenant_id = $2`,
		documentID, tenantID,
	)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("query document tasks: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var taskID uuid.UUID
		var taskType, status string
		var attempts int
		var errorMessage *string
		var updatedAt *time.Time
		if err := rows.Scan(&taskID, &taskType, &status, &attempts, &errorMessage, &updatedAt); err != nil {
			return DocumentDetail{}, fmt.Errorf("scan document task: %w", err)
		}
		stage := TaskStage{
			TaskID:       &taskID,
			Status:       status,
			Attempts:     attempts,
			ErrorMessage: errorMessage,
			UpdatedAt:    updatedAt,
		}
		switch taskType {
		case "document.parse":
			stages.Parse = stage
		case "document.chunk":
			stages.Chunk = stage
		case "document.embed":
			stages.Embed = stage
		}
	}
	if err := rows.Err(); err != nil {
		return DocumentDetail{}, fmt.Errorf("read document tasks: %w", err)
	}

	detail.Stages = stages
	detail.PipelineStatus, detail.ErrorMessage = DeriveDocumentPipeline(detail.Status, docError, stages)
	return detail, nil
}

func (r *PostgresRepository) ListDocuments(ctx context.Context, tenantID uuid.UUID, limit int) ([]DocumentSummary, error) {
	if limit <= 0 {
		return []DocumentSummary{}, nil
	}

	rows, err := r.pool.Query(ctx, `
		SELECT id, tenant_id, original_filename, content_type, status, error_message, created_at, updated_at
		FROM documents
		WHERE tenant_id = $1
		ORDER BY created_at DESC, id DESC
		LIMIT $2`,
		tenantID, limit,
	)
	if err != nil {
		return nil, fmt.Errorf("query documents: %w", err)
	}
	defer rows.Close()

	summaries := []DocumentSummary{}
	docIDs := []uuid.UUID{}
	docErrors := make(map[uuid.UUID]*string)
	for rows.Next() {
		var s DocumentSummary
		var docError *string
		if err := rows.Scan(&s.ID, &s.TenantID, &s.OriginalFilename, &s.ContentType, &s.Status, &docError, &s.CreatedAt, &s.UpdatedAt); err != nil {
			return nil, fmt.Errorf("scan document: %w", err)
		}
		summaries = append(summaries, s)
		docIDs = append(docIDs, s.ID)
		docErrors[s.ID] = docError
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("read documents: %w", err)
	}
	rows.Close()

	if len(summaries) == 0 {
		return []DocumentSummary{}, nil
	}

	taskRows, err := r.pool.Query(ctx, `
		SELECT document_id, id, task_type, status, attempts, error_message, updated_at
		FROM tasks
		WHERE tenant_id = $1 AND document_id = ANY($2)`,
		tenantID, docIDs,
	)
	if err != nil {
		return nil, fmt.Errorf("query document tasks: %w", err)
	}
	defer taskRows.Close()

	stagesByDoc := make(map[uuid.UUID]DocumentStages)
	for _, id := range docIDs {
		stagesByDoc[id] = DefaultDocumentStages()
	}

	for taskRows.Next() {
		var docID, taskID uuid.UUID
		var taskType, status string
		var attempts int
		var errorMessage *string
		var updatedAt *time.Time
		if err := taskRows.Scan(&docID, &taskID, &taskType, &status, &attempts, &errorMessage, &updatedAt); err != nil {
			return nil, fmt.Errorf("scan document task: %w", err)
		}
		stage := TaskStage{
			TaskID:       &taskID,
			Status:       status,
			Attempts:     attempts,
			ErrorMessage: errorMessage,
			UpdatedAt:    updatedAt,
		}
		stages := stagesByDoc[docID]
		switch taskType {
		case "document.parse":
			stages.Parse = stage
		case "document.chunk":
			stages.Chunk = stage
		case "document.embed":
			stages.Embed = stage
		}
		stagesByDoc[docID] = stages
	}
	if err := taskRows.Err(); err != nil {
		return nil, fmt.Errorf("read document tasks: %w", err)
	}

	for i := range summaries {
		stages := stagesByDoc[summaries[i].ID]
		summaries[i].PipelineStatus, summaries[i].ErrorMessage = DeriveDocumentPipeline(summaries[i].Status, docErrors[summaries[i].ID], stages)
	}

	return summaries, nil
}

func (r *PostgresRepository) DeleteTerminalDocument(ctx context.Context, tenantID, documentID uuid.UUID) (string, error) {
	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return "", fmt.Errorf("begin delete terminal document transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	var docStatus, storagePath string
	var docError *string
	err = tx.QueryRow(ctx, `
		SELECT status, error_message, storage_path
		FROM documents
		WHERE id = $1 AND tenant_id = $2
		FOR UPDATE`,
		documentID, tenantID,
	).Scan(&docStatus, &docError, &storagePath)
	if errors.Is(err, pgx.ErrNoRows) {
		return "", ErrDocumentNotFound
	}
	if err != nil {
		return "", fmt.Errorf("lock document: %w", err)
	}

	stages := DefaultDocumentStages()
	rows, err := tx.Query(ctx, `
		SELECT id, task_type, status, attempts, error_message, updated_at
		FROM tasks
		WHERE document_id = $1 AND tenant_id = $2
		FOR UPDATE`,
		documentID, tenantID,
	)
	if err != nil {
		return "", fmt.Errorf("lock document tasks: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var taskID uuid.UUID
		var taskType, status string
		var attempts int
		var errorMessage *string
		var updatedAt *time.Time
		if err := rows.Scan(&taskID, &taskType, &status, &attempts, &errorMessage, &updatedAt); err != nil {
			return "", fmt.Errorf("scan document task: %w", err)
		}
		stage := TaskStage{
			TaskID:       &taskID,
			Status:       status,
			Attempts:     attempts,
			ErrorMessage: errorMessage,
			UpdatedAt:    updatedAt,
		}
		switch taskType {
		case "document.parse":
			stages.Parse = stage
		case "document.chunk":
			stages.Chunk = stage
		case "document.embed":
			stages.Embed = stage
		}
	}
	if err := rows.Err(); err != nil {
		return "", fmt.Errorf("read document tasks: %w", err)
	}
	rows.Close()

	pipelineStatus, _ := DeriveDocumentPipeline(docStatus, docError, stages)
	if pipelineStatus == PipelineStatusProcessing {
		return "", ErrDocumentProcessing
	}

	_, err = tx.Exec(ctx, `
		DELETE FROM documents
		WHERE id = $1 AND tenant_id = $2`,
		documentID, tenantID,
	)
	if err != nil {
		return "", fmt.Errorf("delete document: %w", err)
	}

	if err := tx.Commit(ctx); err != nil {
		return "", fmt.Errorf("commit delete terminal document transaction: %w", err)
	}
	return storagePath, nil
}

// RetryFailedDocument resets a failed document and its associated tasks to allow for reprocessing. It locks the document and its tasks, checks their statuses, and if the document is not already processing or ready, it resets the document's status to "pending", deletes downstream tasks, and either resets the parse task or creates a new one. The function returns the updated DocumentDetail or an error if the operation fails.
func (r *PostgresRepository) RetryFailedDocument(ctx context.Context, tenantID, documentID uuid.UUID) (DocumentDetail, error) {
	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("begin retry document transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	var detail DocumentDetail
	var docError *string
	err = tx.QueryRow(ctx, `
		SELECT id, tenant_id, original_filename, content_type, size_bytes,
		       checksum_sha256, storage_path, status, error_message,
		       parser_version, processed_at, created_at, updated_at
		FROM documents
		WHERE id = $1 AND tenant_id = $2
		FOR UPDATE`, documentID, tenantID,
	).Scan(
		&detail.ID, &detail.TenantID, &detail.OriginalFilename, &detail.ContentType,
		&detail.SizeBytes, &detail.ChecksumSHA256, &detail.StoragePath, &detail.Status,
		&docError, &detail.ParserVersion, &detail.ProcessedAt, &detail.CreatedAt, &detail.UpdatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return DocumentDetail{}, ErrDocumentNotFound
	}
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("lock document: %w", err)
	}

	stages := DefaultDocumentStages()
	rows, err := tx.Query(ctx, `
		SELECT id, task_type, status, attempts, error_message, updated_at
		FROM tasks
		WHERE document_id = $1 AND tenant_id = $2
		FOR UPDATE`, documentID, tenantID)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("lock document tasks: %w", err)
	}
	for rows.Next() {
		var taskID uuid.UUID
		var taskType, status string
		var attempts int
		var errorMessage *string
		var updatedAt *time.Time
		if err := rows.Scan(&taskID, &taskType, &status, &attempts, &errorMessage, &updatedAt); err != nil {
			rows.Close()
			return DocumentDetail{}, fmt.Errorf("scan document task: %w", err)
		}
		stage := TaskStage{
			TaskID:       &taskID,
			Status:       status,
			Attempts:     attempts,
			ErrorMessage: errorMessage,
			UpdatedAt:    updatedAt,
		}
		switch taskType {
		case "document.parse":
			stages.Parse = stage
		case "document.chunk":
			stages.Chunk = stage
		case "document.embed":
			stages.Embed = stage
		}
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return DocumentDetail{}, fmt.Errorf("read document tasks: %w", err)
	}
	rows.Close()

	pipelineStatus, _ := DeriveDocumentPipeline(detail.Status, docError, stages)
	if pipelineStatus == PipelineStatusProcessing {
		return DocumentDetail{}, ErrDocumentProcessing
	}
	if pipelineStatus == PipelineStatusReady {
		return DocumentDetail{}, ErrDocumentAlreadyReady
	}

	now := time.Now().UTC()

	switch {
	case detail.Status != DocumentStatusCompleted || stages.Parse.Status != TaskStatusCompleted:
		err = tx.QueryRow(ctx, `
			UPDATE documents
			SET status = 'pending', error_message = NULL, updated_at = $3
			WHERE id = $1 AND tenant_id = $2
			RETURNING status, updated_at`, documentID, tenantID, now,
		).Scan(&detail.Status, &detail.UpdatedAt)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("reset document status: %w", err)
		}

		_, err = tx.Exec(ctx, `
			DELETE FROM tasks
			WHERE document_id = $1 AND tenant_id = $2 AND task_type IN ('document.chunk', 'document.embed')`,
			documentID, tenantID)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("delete downstream tasks: %w", err)
		}
		stages.Chunk = TaskStage{Status: TaskStatusPending}
		stages.Embed = TaskStage{Status: TaskStatusPending}

		var taskID uuid.UUID
		var updatedAt time.Time
		if stages.Parse.TaskID != nil {
			taskID = *stages.Parse.TaskID
			err = tx.QueryRow(ctx, `
				UPDATE tasks
				SET status = 'queued', attempts = 0, error_message = NULL, queued_at = $3, updated_at = $3
				WHERE id = $1 AND tenant_id = $2
				RETURNING updated_at`, taskID, tenantID, now,
			).Scan(&updatedAt)
			if err != nil {
				return DocumentDetail{}, fmt.Errorf("reset parse task: %w", err)
			}
		} else {
			err = tx.QueryRow(ctx, `
				INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts, queued_at)
				VALUES ($1, $2, $3, 'document.parse', 'queued', 0, $4)
				RETURNING id, updated_at`, uuid.New(), tenantID, documentID, now,
			).Scan(&taskID, &updatedAt)
			if err != nil {
				return DocumentDetail{}, fmt.Errorf("insert parse task: %w", err)
			}
		}
		stages.Parse = TaskStage{
			TaskID:       &taskID,
			Status:       TaskStatusQueued,
			Attempts:     0,
			ErrorMessage: nil,
			UpdatedAt:    &updatedAt,
		}

		payload, err := json.Marshal(documentProcessPayload{
			EventType:   "document.process",
			Version:     1,
			TaskID:      taskID,
			DocumentID:  documentID,
			TenantID:    tenantID,
			StoragePath: detail.StoragePath,
		})
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("marshal parse outbox payload: %w", err)
		}
		_, err = tx.Exec(ctx, upsertOutboxEventSQL, uuid.New(), taskID, "document.process", payload)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("upsert parse outbox event: %w", err)
		}

	case stages.Chunk.Status == TaskStatusFailed:
		_, err = tx.Exec(ctx, `
			DELETE FROM tasks
			WHERE document_id = $1 AND tenant_id = $2 AND task_type = 'document.embed'`,
			documentID, tenantID)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("delete embed task: %w", err)
		}
		stages.Embed = TaskStage{Status: TaskStatusPending}

		taskID := *stages.Chunk.TaskID
		var updatedAt time.Time
		err = tx.QueryRow(ctx, `
			UPDATE tasks
			SET status = 'queued', attempts = 0, error_message = NULL, queued_at = $3, updated_at = $3
			WHERE id = $1 AND tenant_id = $2
			RETURNING updated_at`, taskID, tenantID, now,
		).Scan(&updatedAt)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("reset chunk task: %w", err)
		}
		stages.Chunk = TaskStage{
			TaskID:       &taskID,
			Status:       TaskStatusQueued,
			Attempts:     0,
			ErrorMessage: nil,
			UpdatedAt:    &updatedAt,
		}

		payload, err := json.Marshal(documentChunkPayload{
			EventType:  "document.chunk",
			Version:    1,
			TaskID:     taskID,
			DocumentID: documentID,
			TenantID:   tenantID,
		})
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("marshal chunk outbox payload: %w", err)
		}
		_, err = tx.Exec(ctx, upsertOutboxEventSQL, uuid.New(), taskID, "document.chunk", payload)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("upsert chunk outbox event: %w", err)
		}

	case stages.Embed.Status == TaskStatusFailed:
		taskID := *stages.Embed.TaskID
		var updatedAt time.Time
		err = tx.QueryRow(ctx, `
			UPDATE tasks
			SET status = 'queued', attempts = 0, error_message = NULL, queued_at = $3, updated_at = $3
			WHERE id = $1 AND tenant_id = $2
			RETURNING updated_at`, taskID, tenantID, now,
		).Scan(&updatedAt)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("reset embed task: %w", err)
		}
		stages.Embed = TaskStage{
			TaskID:       &taskID,
			Status:       TaskStatusQueued,
			Attempts:     0,
			ErrorMessage: nil,
			UpdatedAt:    &updatedAt,
		}

		payload, err := json.Marshal(documentEmbedPayload{
			EventType:  "document.embed",
			Version:    1,
			TaskID:     taskID,
			DocumentID: documentID,
			TenantID:   tenantID,
		})
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("marshal embed outbox payload: %w", err)
		}
		_, err = tx.Exec(ctx, upsertOutboxEventSQL, uuid.New(), taskID, "document.embed", payload)
		if err != nil {
			return DocumentDetail{}, fmt.Errorf("upsert embed outbox event: %w", err)
		}
	}

	err = tx.QueryRow(ctx, `
		SELECT
			(SELECT COUNT(*) FROM document_pages WHERE document_id = $1),
			(SELECT COUNT(*) FROM document_chunks WHERE document_id = $1),
			(SELECT COUNT(*) FROM document_embeddings WHERE document_id = $1)`,
		documentID,
	).Scan(&detail.PageCount, &detail.ChunkCount, &detail.EmbeddingCount)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("query document counts: %w", err)
	}

	detail.Stages = stages
	detail.PipelineStatus, detail.ErrorMessage = DeriveDocumentPipeline(detail.Status, nil, stages)

	if err := tx.Commit(ctx); err != nil {
		return DocumentDetail{}, fmt.Errorf("commit retry document transaction: %w", err)
	}
	return detail, nil
}

func boundErrorMessage(message string) string {
	runes := []rune(message)
	if len(runes) <= maxErrorMessageLength {
		return message
	}
	return string(runes[:maxErrorMessageLength])
}
