package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/pgconn" // For handling PostgreSQL-specific errors
)

const documentsTenantChecksumUniqueIdx = "documents_tenant_checksum_unique_idx"

type taskQuerier interface {
	Query(ctx context.Context, sql string, args ...any) (pgx.Rows, error)
}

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

// GetDocument retrieves a document's details, including its stages and pipeline status, from the database based on the provided tenant ID and document ID. It returns a DocumentDetail struct containing the document's information or an error if the document is not found or if there was an issue with the query.
func (r *PostgresRepository) GetDocument(ctx context.Context, tenantID, documentID uuid.UUID) (DocumentDetail, error) {
	var detail DocumentDetail
	var docError *string
	var metadataRaw []byte
	err := r.pool.QueryRow(ctx, `
		SELECT d.id, d.tenant_id, d.original_filename, d.content_type, d.size_bytes,
		       d.checksum_sha256, d.storage_path, d.status, d.metadata, d.error_message,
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
		&metadataRaw, &docError, &detail.ParserVersion, &detail.ProcessedAt,
		&detail.CreatedAt, &detail.UpdatedAt,
		&detail.PageCount, &detail.ChunkCount, &detail.EmbeddingCount,
	)
	if errors.Is(err, pgx.ErrNoRows) {
		return DocumentDetail{}, ErrDocumentNotFound
	}
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("query document: %w", err)
	}

	docMetadata, err := unmarshalMetadata(metadataRaw)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("unmarshal document metadata: %w", err)
	}
	detail.Metadata = docMetadata

	stages, err := queryDocumentStages(ctx, r.pool, tenantID, documentID, false)
	if err != nil {
		return DocumentDetail{}, err
	}

	detail.Stages = stages
	detail.PipelineStatus, detail.ErrorMessage = DeriveDocumentPipeline(detail.Status, docError, stages)
	return detail, nil
}

func (r *PostgresRepository) ListDocuments(ctx context.Context, tenantID uuid.UUID, limit int, metadataFilter map[string]any) ([]DocumentSummary, error) {
	if limit <= 0 {
		return []DocumentSummary{}, nil
	}

	query := `
		SELECT id, tenant_id, original_filename, content_type, status, metadata, error_message, created_at, updated_at
		FROM documents
		WHERE tenant_id = $1
		ORDER BY created_at DESC, id DESC
		LIMIT $2`
	args := []any{tenantID, limit}

	if len(metadataFilter) > 0 {
		filterJSON, err := marshalMetadata(metadataFilter)
		if err != nil {
			return nil, fmt.Errorf("marshal metadata filter: %w", err)
		}
		query = `
		SELECT id, tenant_id, original_filename, content_type, status, metadata, error_message, created_at, updated_at
		FROM documents
		WHERE tenant_id = $1 AND metadata @> $2::jsonb
		ORDER BY created_at DESC, id DESC
		LIMIT $3`
		args = []any{tenantID, filterJSON, limit}
	}

	rows, err := r.pool.Query(ctx, query, args...)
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
		var metadataRaw []byte
		if err := rows.Scan(&s.ID, &s.TenantID, &s.OriginalFilename, &s.ContentType, &s.Status, &metadataRaw, &docError, &s.CreatedAt, &s.UpdatedAt); err != nil {
			return nil, fmt.Errorf("scan document: %w", err)
		}
		docMetadata, err := unmarshalMetadata(metadataRaw)
		if err != nil {
			return nil, fmt.Errorf("unmarshal document metadata: %w", err)
		}
		s.Metadata = docMetadata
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
		stages := stagesByDoc[docID]
		assignTaskStage(&stages, taskType, TaskStage{
			TaskID:       &taskID,
			Status:       status,
			Attempts:     attempts,
			ErrorMessage: errorMessage,
			UpdatedAt:    updatedAt,
		})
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

// RetryFailedDocument resets a failed document and its associated tasks to allow for reprocessing. It locks the document and its tasks, checks their statuses, and if the document is not already processing or ready, it resets the document's status to "pending", deletes downstream tasks, and either resets the parse task or creates a new one. The function returns the updated DocumentDetail or an error if the operation fails.
func (r *PostgresRepository) RetryFailedDocument(ctx context.Context, tenantID, documentID uuid.UUID) (DocumentDetail, error) {
	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("begin retry document transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	var detail DocumentDetail
	var docError *string
	var metadataRaw []byte
	err = tx.QueryRow(ctx, `
		SELECT id, tenant_id, original_filename, content_type, size_bytes,
		       checksum_sha256, storage_path, status, metadata, error_message,
		       parser_version, processed_at, created_at, updated_at
		FROM documents
		WHERE id = $1 AND tenant_id = $2
		FOR UPDATE`, documentID, tenantID,
	).Scan(
		&detail.ID, &detail.TenantID, &detail.OriginalFilename, &detail.ContentType,
		&detail.SizeBytes, &detail.ChecksumSHA256, &detail.StoragePath, &detail.Status,
		&metadataRaw, &docError, &detail.ParserVersion, &detail.ProcessedAt, &detail.CreatedAt, &detail.UpdatedAt)
	if errors.Is(err, pgx.ErrNoRows) {
		return DocumentDetail{}, ErrDocumentNotFound
	}
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("lock document: %w", err)
	}

	docMetadata, err := unmarshalMetadata(metadataRaw)
	if err != nil {
		return DocumentDetail{}, fmt.Errorf("unmarshal document metadata: %w", err)
	}
	detail.Metadata = docMetadata

	stages, err := queryDocumentStages(ctx, tx, tenantID, documentID, true)
	if err != nil {
		return DocumentDetail{}, err
	}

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
		if stages.Parse.TaskID != nil {
			taskID = *stages.Parse.TaskID
		} else {
			err = tx.QueryRow(ctx, `
				INSERT INTO tasks (id, tenant_id, document_id, task_type, status, attempts, queued_at)
				VALUES ($1, $2, $3, 'document.parse', 'queued', 0, $4)
				RETURNING id`, uuid.New(), tenantID, documentID, now,
			).Scan(&taskID)
			if err != nil {
				return DocumentDetail{}, fmt.Errorf("insert parse task: %w", err)
			}
		}
		stages.Parse, err = resetTaskAndUpsertOutbox(ctx, tx, tenantID, taskID, now, "parse", EventTypeProcess, ProcessEventPayload{
			EventType:   EventTypeProcess,
			Version:     1,
			TaskID:      taskID,
			DocumentID:  documentID,
			TenantID:    tenantID,
			StoragePath: detail.StoragePath,
		})
		if err != nil {
			return DocumentDetail{}, err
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
		stages.Chunk, err = resetTaskAndUpsertOutbox(ctx, tx, tenantID, taskID, now, "chunk", EventTypeChunk, TaskEventPayload{
			EventType:  EventTypeChunk,
			Version:    1,
			TaskID:     taskID,
			DocumentID: documentID,
			TenantID:   tenantID,
		})
		if err != nil {
			return DocumentDetail{}, err
		}

	case stages.Embed.Status == TaskStatusFailed:
		taskID := *stages.Embed.TaskID
		stages.Embed, err = resetTaskAndUpsertOutbox(ctx, tx, tenantID, taskID, now, "embed", EventTypeEmbed, TaskEventPayload{
			EventType:  EventTypeEmbed,
			Version:    1,
			TaskID:     taskID,
			DocumentID: documentID,
			TenantID:   tenantID,
		})
		if err != nil {
			return DocumentDetail{}, err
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

func resetTaskAndUpsertOutbox(ctx context.Context, tx pgx.Tx, tenantID, taskID uuid.UUID, now time.Time, stageLabel, eventType string, payload any) (TaskStage, error) {
	var updatedAt time.Time
	err := tx.QueryRow(ctx, `
		UPDATE tasks
		SET status = 'queued', attempts = 0, error_message = NULL, queued_at = $3, updated_at = $3
		WHERE id = $1 AND tenant_id = $2
		RETURNING updated_at`, taskID, tenantID, now,
	).Scan(&updatedAt)
	if err != nil {
		return TaskStage{}, fmt.Errorf("reset %s task: %w", stageLabel, err)
	}

	encodedPayload, err := json.Marshal(payload)
	if err != nil {
		return TaskStage{}, fmt.Errorf("marshal %s outbox payload: %w", stageLabel, err)
	}
	if _, err := tx.Exec(ctx, upsertOutboxEventSQL, uuid.New(), taskID, eventType, encodedPayload); err != nil {
		return TaskStage{}, fmt.Errorf("upsert %s outbox event: %w", stageLabel, err)
	}

	return TaskStage{
		TaskID:       &taskID,
		Status:       TaskStatusQueued,
		Attempts:     0,
		ErrorMessage: nil,
		UpdatedAt:    &updatedAt,
	}, nil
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

func assignTaskStage(stages *DocumentStages, taskType string, stage TaskStage) {
	switch taskType {
	case TaskTypeParse:
		stages.Parse = stage
	case TaskTypeChunk:
		stages.Chunk = stage
	case TaskTypeEmbed:
		stages.Embed = stage
	}
}

func queryDocumentStages(ctx context.Context, q taskQuerier, tenantID, documentID uuid.UUID, forUpdate bool) (DocumentStages, error) {
	query := `
		SELECT id, task_type, status, attempts, error_message, updated_at
		FROM tasks
		WHERE document_id = $1 AND tenant_id = $2`
	queryErrPrefix := "query document tasks"
	if forUpdate {
		query += "\n\t\tFOR UPDATE"
		queryErrPrefix = "lock document tasks"
	}

	rows, err := q.Query(ctx, query, documentID, tenantID)
	if err != nil {
		return DocumentStages{}, fmt.Errorf("%s: %w", queryErrPrefix, err)
	}
	defer rows.Close()

	stages := DefaultDocumentStages()
	for rows.Next() {
		var taskID uuid.UUID
		var taskType, status string
		var attempts int
		var errorMessage *string
		var updatedAt *time.Time
		if err := rows.Scan(&taskID, &taskType, &status, &attempts, &errorMessage, &updatedAt); err != nil {
			return DocumentStages{}, fmt.Errorf("scan document task: %w", err)
		}
		assignTaskStage(&stages, taskType, TaskStage{
			TaskID:       &taskID,
			Status:       status,
			Attempts:     attempts,
			ErrorMessage: errorMessage,
			UpdatedAt:    updatedAt,
		})
	}
	if err := rows.Err(); err != nil {
		return DocumentStages{}, fmt.Errorf("read document tasks: %w", err)
	}
	return stages, nil
}
