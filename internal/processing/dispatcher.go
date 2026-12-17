package processing

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"log/slog"
	"time"

	"ragorchestrator/internal/store"
)

const defaultTaskProcessingTimeout = 5 * time.Minute

type Metrics interface {
	IncOutboxEvent(eventType, outcome string)
	AddStaleTasksFailed(count int64)
}

type Config struct {
	PollInterval          time.Duration
	BatchSize             int
	Lease                 time.Duration
	RetryBase             time.Duration
	RetryMax              time.Duration
	TaskProcessingTimeout time.Duration
	Clock                 func() time.Time
	Logger                *log.Logger
	SLogger               *slog.Logger
	Metrics               Metrics
}

type Dispatcher struct {
	repo      store.OutboxRepository
	publisher Publisher
	cfg       Config
}

func NewDispatcher(repo store.OutboxRepository, publisher Publisher, cfg Config) (*Dispatcher, error) {
	if repo == nil {
		return nil, errors.New("outbox repository is required")
	}
	if publisher == nil {
		return nil, errors.New("outbox publisher is required")
	}
	if cfg.BatchSize <= 0 {
		return nil, errors.New("outbox batch size must be greater than zero")
	}
	if cfg.PollInterval <= 0 {
		return nil, errors.New("outbox poll interval must be greater than zero")
	}
	if cfg.Lease <= 0 {
		return nil, errors.New("outbox lease must be greater than zero")
	}
	if cfg.RetryBase <= 0 {
		return nil, errors.New("outbox retry base must be greater than zero")
	}
	if cfg.RetryMax < cfg.RetryBase {
		return nil, errors.New("outbox retry max must be at least retry base")
	}
	if cfg.TaskProcessingTimeout < 0 {
		return nil, errors.New("outbox task processing timeout must be greater than zero")
	}
	if cfg.TaskProcessingTimeout == 0 {
		cfg.TaskProcessingTimeout = defaultTaskProcessingTimeout
	}
	if cfg.Clock == nil {
		return nil, errors.New("outbox clock is required")
	}
	if cfg.Logger == nil {
		cfg.Logger = log.Default()
	}
	return &Dispatcher{repo: repo, publisher: publisher, cfg: cfg}, nil
}

func (d *Dispatcher) Run(ctx context.Context) error {
	for {
		if ctx.Err() != nil {
			return nil
		}

		if err := d.dispatchBatch(ctx, d.cfg.Clock()); err != nil {
			if d.cfg.SLogger != nil {
				d.cfg.SLogger.ErrorContext(ctx, "outbox_dispatch_failed", slog.String("error", err.Error()))
			} else {
				d.cfg.Logger.Printf("outbox: dispatch batch failed: %v", err)
			}
		}
		if ctx.Err() != nil {
			return nil
		}

		timer := time.NewTimer(d.cfg.PollInterval)
		select {
		case <-ctx.Done():
			if !timer.Stop() {
				select {
				case <-timer.C:
				default:
				}
			}
			return nil
		case <-timer.C:
		}
	}
}

func (d *Dispatcher) dispatchBatch(ctx context.Context, now time.Time) error {
	staleCount, staleErr := d.repo.FailStaleProcessingTasks(ctx, now.Add(-d.cfg.TaskProcessingTimeout), now, d.cfg.BatchSize)
	// If there are stale tasks, we log the count and any error that occurred while failing them. This helps in monitoring and debugging the outbox processing.
	if d.cfg.Metrics != nil && staleCount > 0 {
		d.cfg.Metrics.AddStaleTasksFailed(int64(staleCount))
	}

	messages, err := d.repo.ClaimOutboxEvents(ctx, now, d.cfg.Lease, d.cfg.BatchSize)
	if err != nil {
		return firstError(staleErr, err)
	}

	firstErr := staleErr
	for _, message := range messages {
		var publishErr error
		switch message.EventType {
		case ProcessEventType:
			event, err := decodeOutboxEvent(message, ProcessEventType, func(e ProcessEvent) (string, int) {
				return e.EventType, e.Version
			})
			if err != nil {
				firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
				continue
			}
			publishErr = d.publisher.PublishDocumentProcess(ctx, event)
		case ChunkEventType:
			event, err := decodeOutboxEvent(message, ChunkEventType, func(e ChunkEvent) (string, int) {
				return e.EventType, e.Version
			})
			if err != nil {
				firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
				continue
			}
			publishErr = d.publisher.PublishDocumentChunk(ctx, event)
		case EmbedEventType:
			event, err := decodeOutboxEvent(message, EmbedEventType, func(e EmbedEvent) (string, int) {
				return e.EventType, e.Version
			})
			if err != nil {
				firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
				continue
			}
			publishErr = d.publisher.PublishDocumentEmbed(ctx, event)
		default:
			err := fmt.Errorf("unsupported outbox event type %q", message.EventType)
			firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
			continue
		}
		if publishErr != nil {
			firstErr = firstError(firstErr, d.reschedule(ctx, message, now, publishErr))
			continue
		}

		if err := d.repo.MarkOutboxPublished(ctx, message.ID, now); err != nil {
			firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
			continue
		}
		if d.cfg.Metrics != nil {
			d.cfg.Metrics.IncOutboxEvent(message.EventType, "published")
		}
	}
	return firstErr
}

func decodeOutboxEvent[T any](message store.OutboxMessage, expectedType string, meta func(T) (string, int)) (T, error) {
	var event T
	if err := json.Unmarshal(message.Payload, &event); err != nil {
		var zero T
		return zero, fmt.Errorf("decode outbox payload: %w", err)
	}
	eventType, version := meta(event)
	if message.EventType != expectedType || eventType != message.EventType {
		var zero T
		return zero, fmt.Errorf("outbox event type %q does not match row type %q", eventType, message.EventType)
	}
	if version != 1 {
		var zero T
		return zero, fmt.Errorf("unsupported outbox event version %d for type %q", version, message.EventType)
	}
	return event, nil
}

func (d *Dispatcher) reschedule(ctx context.Context, message store.OutboxMessage, now time.Time, cause error) error {
	if d.cfg.Metrics != nil {
		d.cfg.Metrics.IncOutboxEvent(message.EventType, "retry")
	}
	err := d.repo.RescheduleOutboxEvent(
		ctx,
		message.ID,
		now.Add(d.retryDelay(message.Attempts)),
		store.BoundErrorMessage(cause.Error()),
	)
	return err
}

func (d *Dispatcher) retryDelay(attempts int) time.Duration {
	if attempts <= 1 {
		return d.cfg.RetryBase
	}

	delay := d.cfg.RetryBase
	for attempt := 1; attempt < attempts; attempt++ {
		if delay >= d.cfg.RetryMax || delay > d.cfg.RetryMax/2 {
			return d.cfg.RetryMax
		}
		delay *= 2
	}
	return delay
}

func firstError(first, next error) error {
	if first != nil {
		return first
	}
	return next
}
