package store

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
)

type taskQuerier interface {
	Query(ctx context.Context, sql string, args ...any) (pgx.Rows, error)
}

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

func buildListDocumentsQuery(tenantID uuid.UUID, limit int, metadataFilterJSON []byte) (string, []any) {
	where := "WHERE tenant_id = $1"
	args := []any{tenantID}
	limitPlaceholder := "$2"
	if len(metadataFilterJSON) > 0 {
		where += " AND metadata @> $2::jsonb"
		args = append(args, metadataFilterJSON)
		limitPlaceholder = "$3"
	}
	args = append(args, limit)
	query := fmt.Sprintf(`
		SELECT id, tenant_id, original_filename, content_type, status, metadata, error_message, created_at, updated_at
		FROM documents
		%s
		ORDER BY created_at DESC, id DESC
		LIMIT %s`, where, limitPlaceholder)
	return query, args
}

func (r *PostgresRepository) ListDocuments(ctx context.Context, tenantID uuid.UUID, limit int, metadataFilter map[string]any) ([]DocumentSummary, error) {
	if limit <= 0 {
		return []DocumentSummary{}, nil
	}

	var filterJSON []byte
	if len(metadataFilter) > 0 {
		var err error
		filterJSON, err = marshalMetadata(metadataFilter)
		if err != nil {
			return nil, fmt.Errorf("marshal metadata filter: %w", err)
		}
	}

	query, args := buildListDocumentsQuery(tenantID, limit, filterJSON)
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
		assignTaskStage(&stages, taskType, newTaskStage(taskID, status, attempts, errorMessage, updatedAt))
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

func newTaskStage(taskID uuid.UUID, status string, attempts int, errorMessage *string, updatedAt *time.Time) TaskStage {
	return TaskStage{
		TaskID:       &taskID,
		Status:       status,
		Attempts:     attempts,
		ErrorMessage: errorMessage,
		UpdatedAt:    updatedAt,
	}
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
		assignTaskStage(&stages, taskType, newTaskStage(taskID, status, attempts, errorMessage, updatedAt))
	}
	if err := rows.Err(); err != nil {
		return DocumentStages{}, fmt.Errorf("read document tasks: %w", err)
	}
	return stages, nil
}
