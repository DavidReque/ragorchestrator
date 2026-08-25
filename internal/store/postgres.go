package store

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgxpool"
)

const maxErrorMessageLength = 1024

type PostgresRepository struct {
	pool *pgxpool.Pool
}

var _ Repository = (*PostgresRepository)(nil)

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

func (r *PostgresRepository) CreateDocumentAndTask(ctx context.Context, document Document, task Task) error {
	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return fmt.Errorf("begin document/task transaction: %w", err)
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
		INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts)
		VALUES ($1, $2, $3, $4, $5, $6)`,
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

	if err := tx.Commit(ctx); err != nil {
		return fmt.Errorf("commit document/task transaction: %w", err)
	}
	return nil
}

func (r *PostgresRepository) MarkQueued(ctx context.Context, taskID, documentID uuid.UUID, queuedAt time.Time) error {
	result, err := r.pool.Exec(ctx, `
		UPDATE tasks
		SET status = $1, queued_at = $2, updated_at = NOW()
		WHERE id = $3 AND document_id = $4`,
		TaskStatusQueued, queuedAt, taskID, documentID)
	if err != nil {
		return fmt.Errorf("mark task queued: %w", err)
	}
	if result.RowsAffected() != 1 {
		return fmt.Errorf("task %s for document %s not found", taskID, documentID)
	}
	return nil
}

// MarkFailed marks a document and its associated task as failed in the database. It updates the status and error message for both the document and task, and ensures that the changes are made within a transaction. If any part of the operation fails, it rolls back the transaction and returns an error.
func (r *PostgresRepository) MarkFailed(ctx context.Context, taskID, documentID uuid.UUID, message string) error {
	message = boundErrorMessage(message)

	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return fmt.Errorf("begin failed transition: %w", err)
	}
	defer tx.Rollback(ctx)

	result, err := tx.Exec(ctx, `
		UPDATE documents
		SET status = $1, error_message = $2, updated_at = NOW()
		WHERE id = $3`,
		DocumentStatusFailed, message, documentID)
	if err != nil {
		return fmt.Errorf("mark document failed: %w", err)
	}
	if result.RowsAffected() != 1 {
		return fmt.Errorf("document %s not found", documentID)
	}

	result, err = tx.Exec(ctx, `
		UPDATE tasks
		SET status = $1, error_message = $2, updated_at = NOW()
		WHERE id = $3 AND document_id = $4`,
		TaskStatusFailed, message, taskID, documentID)
	if err != nil {
		return fmt.Errorf("mark task failed: %w", err)
	}
	if result.RowsAffected() != 1 {
		return fmt.Errorf("task %s for document %s not found", taskID, documentID)
	}

	if err := tx.Commit(ctx); err != nil {
		return fmt.Errorf("commit failed transition: %w", err)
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
