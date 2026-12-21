package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn"
)

const documentsTenantChecksumUniqueIdx = "documents_tenant_checksum_unique_idx"

func (r *PostgresRepository) CreateDocumentTaskAndOutbox(ctx context.Context, document Document, task Task, event OutboxEvent) error {
	metadataJSON, err := marshalMetadata(document.Metadata)
	if err != nil {
		return fmt.Errorf("marshal document metadata: %w", err)
	}

	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return fmt.Errorf("begin document/task/outbox transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	_, err = tx.Exec(ctx, `
		INSERT INTO documents (
			id, tenant_id, original_filename, content_type, size_bytes,
			checksum_sha256, storage_path, status, metadata
		) VALUES ($1, $2, $3, $4, $5, NULLIF($6, ''), $7, $8, $9::jsonb)`,
		document.ID,
		document.TenantID,
		document.OriginalFilename,
		document.ContentType,
		document.SizeBytes,
		document.ChecksumSHA256,
		document.StoragePath,
		document.Status,
		metadataJSON,
	)
	if err != nil {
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

func (r *PostgresRepository) UpdateDocumentMetadata(ctx context.Context, tenantID, documentID uuid.UUID, metadata map[string]any) (DocumentDetail, error) {
	metadataJSON, err := marshalMetadata(metadata)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("marshal document metadata: %w", err)
	}

	var updatedID uuid.UUID
	err = r.pool.QueryRow(ctx, `
		UPDATE documents
		SET metadata = $1::jsonb, updated_at = NOW()
		WHERE tenant_id = $2 AND id = $3
		RETURNING id`,
		metadataJSON, tenantID, documentID,
	).Scan(&updatedID)
	if errors.Is(err, pgx.ErrNoRows) {
		return DocumentDetail{}, ErrDocumentNotFound
	}
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("update document metadata: %w", err)
	}

	return r.GetDocument(ctx, tenantID, documentID)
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

	stages, err := queryDocumentStages(ctx, tx, tenantID, documentID, true)
	if err != nil {
		return "", err
	}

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

func marshalMetadata(m map[string]any) ([]byte, error) {
	if len(m) == 0 {
		return []byte("{}"), nil
	}
	return json.Marshal(m)
}

func unmarshalMetadata(raw []byte) (map[string]any, error) {
	if len(raw) == 0 {
		return map[string]any{}, nil
	}
	var m map[string]any
	if err := json.Unmarshal(raw, &m); err != nil {
		return nil, err
	}
	if m == nil {
		return map[string]any{}, nil
	}
	return m, nil
}
