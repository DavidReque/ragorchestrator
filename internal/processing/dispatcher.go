package processing

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"time"

	"ragorchestrator/internal/store"
)

const (
	maxErrorMessageRunes         = 1024 // Maximum number of runes to store in the error message field of the outbox event. This limit is set to prevent excessively long error messages from being stored, which could lead to performance issues or storage constraints. By bounding the error message length, we ensure that only relevant and concise information is retained for debugging and analysis purposes.
	defaultTaskProcessingTimeout = 5 * time.Minute
)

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
			d.cfg.Logger.Printf("outbox: dispatch batch failed: %v", err)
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
			event, err := decodeProcessEvent(message)
			if err != nil {
				firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
				continue
			}
			publishErr = d.publisher.PublishDocumentProcess(ctx, event)
		case ChunkEventType:
			event, err := decodeChunkEvent(message)
			if err != nil {
				firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
				continue
			}
			publishErr = d.publisher.PublishDocumentChunk(ctx, event)
		case EmbedEventType:
			event, err := decodeEmbedEvent(message)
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

func decodeProcessEvent(message store.OutboxMessage) (ProcessEvent, error) {
	var event ProcessEvent
	if err := json.Unmarshal(message.Payload, &event); err != nil {
		return ProcessEvent{}, fmt.Errorf("decode outbox payload: %w", err)
	}
	if message.EventType != ProcessEventType || event.EventType != message.EventType {
		return ProcessEvent{}, fmt.Errorf("outbox event type %q does not match row type %q", event.EventType, message.EventType)
	}
	if event.Version != 1 {
		return ProcessEvent{}, fmt.Errorf("unsupported outbox event version %d for type %q", event.Version, message.EventType)
	}
	return event, nil
}

func decodeChunkEvent(message store.OutboxMessage) (ChunkEvent, error) {
	var event ChunkEvent
	if err := json.Unmarshal(message.Payload, &event); err != nil {
		return ChunkEvent{}, fmt.Errorf("decode outbox payload: %w", err)
	}
	if message.EventType != ChunkEventType || event.EventType != message.EventType {
		return ChunkEvent{}, fmt.Errorf("outbox event type %q does not match row type %q", event.EventType, message.EventType)
	}
	if event.Version != 1 {
		return ChunkEvent{}, fmt.Errorf("unsupported outbox event version %d for type %q", event.Version, message.EventType)
	}
	return event, nil
}

func decodeEmbedEvent(message store.OutboxMessage) (EmbedEvent, error) {
	var event EmbedEvent
	if err := json.Unmarshal(message.Payload, &event); err != nil {
		return EmbedEvent{}, fmt.Errorf("decode outbox payload: %w", err)
	}
	if message.EventType != EmbedEventType || event.EventType != message.EventType {
		return EmbedEvent{}, fmt.Errorf("outbox event type %q does not match row type %q", event.EventType, message.EventType)
	}
	if event.Version != 1 {
		return EmbedEvent{}, fmt.Errorf("unsupported outbox event version %d for type %q", event.Version, message.EventType)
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
		boundErrorMessage(cause.Error()),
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

func boundErrorMessage(message string) string {
	runes := []rune(message)
	if len(runes) <= maxErrorMessageRunes {
		return message
	}
	return string(runes[:maxErrorMessageRunes])
}

func firstError(first, next error) error {
	if first != nil {
		return first
	}
	return next
}
