package store

import (
	"context"
	"errors"
	"fmt"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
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
		WHERE id = $1 AND status = 'processing'`, eventID, availableAt, BoundErrorMessage(lastError))
	if err != nil {
		return fmt.Errorf("reschedule outbox event %s: %w", eventID, err)
	}
	if result.RowsAffected() != 1 {
		return fmt.Errorf("outbox event %s is not processing", eventID)
	}
	return nil
}

// FailOutboxEvent marks a processing outbox event, its active task, and (for parse tasks) its parent document as failed.
func (r *PostgresRepository) FailOutboxEvent(ctx context.Context, eventID uuid.UUID, now time.Time, message string) error {
	tx, err := r.pool.Begin(ctx)
	if err != nil {
		return fmt.Errorf("begin fail outbox event transaction: %w", err)
	}
	defer tx.Rollback(ctx)

	boundedMessage := BoundErrorMessage(message)
	var taskID uuid.UUID
	err = tx.QueryRow(ctx, `
		UPDATE outbox_events
		SET status = 'failed', locked_until = NULL, last_error = $2
		WHERE id = $1 AND status = 'processing'
		RETURNING task_id`, eventID, boundedMessage).Scan(&taskID)
	if errors.Is(err, pgx.ErrNoRows) {
		return fmt.Errorf("outbox event %s is not processing", eventID)
	}
	if err != nil {
		return fmt.Errorf("fail outbox event %s: %w", eventID, err)
	}

	var taskType string
	var documentID uuid.UUID
	err = tx.QueryRow(ctx, `
		UPDATE tasks
		SET status = 'failed', error_message = $3, updated_at = $2
		WHERE id = $1 AND status IN ('queued', 'processing')
		RETURNING task_type, document_id`, taskID, now, boundedMessage).Scan(&taskType, &documentID)
	if err != nil && !errors.Is(err, pgx.ErrNoRows) {
		return fmt.Errorf("fail task for outbox event %s: %w", eventID, err)
	}

	if err == nil && taskType == TaskTypeParse {
		_, err = tx.Exec(ctx, `
			UPDATE documents
			SET status = 'failed', error_message = $3, updated_at = $2
			WHERE id = $1 AND status IN ('pending', 'processing')`, documentID, now, boundedMessage)
		if err != nil {
			return fmt.Errorf("fail document for outbox event %s: %w", eventID, err)
		}
	}

	if err := tx.Commit(ctx); err != nil {
		return fmt.Errorf("commit fail outbox event transaction: %w", err)
	}
	return nil
}

// FailStaleProcessingTasks marks processing tasks older than staleBefore (and pending/processing parse documents) as failed.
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
		if taskType == TaskTypeParse {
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
