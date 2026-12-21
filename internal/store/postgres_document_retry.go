package store

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

// RetryFailedDocument resets the first failed stage of a failed document and re-enqueues its outbox event.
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
		err = retryFromParse(ctx, tx, tenantID, &detail, &stages, now)
	case stages.Chunk.Status == TaskStatusFailed:
		err = retryChunk(ctx, tx, tenantID, &detail, &stages, now)
	case stages.Embed.Status == TaskStatusFailed:
		err = retryEmbed(ctx, tx, tenantID, &detail, &stages, now)
	}
	if err != nil {
		return DocumentDetail{}, err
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

func retryFromParse(ctx context.Context, tx pgx.Tx, tenantID uuid.UUID, detail *DocumentDetail, stages *DocumentStages, now time.Time) error {
	err := tx.QueryRow(ctx, `
		UPDATE documents
		SET status = 'pending', error_message = NULL, updated_at = $3
		WHERE id = $1 AND tenant_id = $2
		RETURNING status, updated_at`, detail.ID, tenantID, now,
	).Scan(&detail.Status, &detail.UpdatedAt)
	if err != nil {
		return fmt.Errorf("reset document status: %w", err)
	}

	_, err = tx.Exec(ctx, `
		DELETE FROM tasks
		WHERE document_id = $1 AND tenant_id = $2 AND task_type IN ('document.chunk', 'document.embed')`,
		detail.ID, tenantID)
	if err != nil {
		return fmt.Errorf("delete downstream tasks: %w", err)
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
			RETURNING id`, uuid.New(), tenantID, detail.ID, now,
		).Scan(&taskID)
		if err != nil {
			return fmt.Errorf("insert parse task: %w", err)
		}
	}
	stages.Parse, err = resetTaskAndUpsertOutbox(ctx, tx, tenantID, taskID, now, "parse", EventTypeProcess, ProcessEventPayload{
		EventType:   EventTypeProcess,
		Version:     EventVersion,
		TaskID:      taskID,
		DocumentID:  detail.ID,
		TenantID:    tenantID,
		StoragePath: detail.StoragePath,
	})
	return err
}

func retryChunk(ctx context.Context, tx pgx.Tx, tenantID uuid.UUID, detail *DocumentDetail, stages *DocumentStages, now time.Time) error {
	_, err := tx.Exec(ctx, `
		DELETE FROM tasks
		WHERE document_id = $1 AND tenant_id = $2 AND task_type = 'document.embed'`,
		detail.ID, tenantID)
	if err != nil {
		return fmt.Errorf("delete embed task: %w", err)
	}
	stages.Embed = TaskStage{Status: TaskStatusPending}

	taskID := *stages.Chunk.TaskID
	stages.Chunk, err = resetTaskAndUpsertOutbox(ctx, tx, tenantID, taskID, now, "chunk", EventTypeChunk, TaskEventPayload{
		EventType:  EventTypeChunk,
		Version:    EventVersion,
		TaskID:     taskID,
		DocumentID: detail.ID,
		TenantID:   tenantID,
	})
	return err
}

func retryEmbed(ctx context.Context, tx pgx.Tx, tenantID uuid.UUID, detail *DocumentDetail, stages *DocumentStages, now time.Time) error {
	taskID := *stages.Embed.TaskID
	var err error
	stages.Embed, err = resetTaskAndUpsertOutbox(ctx, tx, tenantID, taskID, now, "embed", EventTypeEmbed, TaskEventPayload{
		EventType:  EventTypeEmbed,
		Version:    EventVersion,
		TaskID:     taskID,
		DocumentID: detail.ID,
		TenantID:   tenantID,
	})
	return err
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
