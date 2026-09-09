package outbox

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"time"

	"ragorchestrator/internal/queue"
	"ragorchestrator/internal/store"
)

const (
	processEventType     = "document.process"
	maxErrorMessageRunes = 1024
)

type Config struct {
	PollInterval time.Duration
	BatchSize    int
	Lease        time.Duration
	RetryBase    time.Duration
	RetryMax     time.Duration
	Clock        func() time.Time
	Logger       *log.Logger
}

type Dispatcher struct {
	repo      store.OutboxRepository
	publisher queue.Publisher
	cfg       Config
}

func NewDispatcher(repo store.OutboxRepository, publisher queue.Publisher, cfg Config) (*Dispatcher, error) {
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
	messages, err := d.repo.ClaimOutboxEvents(ctx, now, d.cfg.Lease, d.cfg.BatchSize)
	if err != nil {
		return err
	}

	var firstErr error
	for _, message := range messages {
		event, err := decodeProcessEvent(message)
		if err != nil {
			firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
			continue
		}

		if err := d.publisher.PublishDocumentProcess(ctx, event); err != nil {
			firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
			continue
		}

		if err := d.repo.MarkOutboxPublished(ctx, message.ID, now); err != nil {
			firstErr = firstError(firstErr, d.reschedule(ctx, message, now, err))
		}
	}
	return firstErr
}

func decodeProcessEvent(message store.OutboxMessage) (queue.ProcessEvent, error) {
	var event queue.ProcessEvent
	if err := json.Unmarshal(message.Payload, &event); err != nil {
		return queue.ProcessEvent{}, fmt.Errorf("decode outbox payload: %w", err)
	}
	if message.EventType != processEventType || event.EventType != message.EventType {
		return queue.ProcessEvent{}, fmt.Errorf("outbox event type %q does not match row type %q", event.EventType, message.EventType)
	}
	return event, nil
}

func (d *Dispatcher) reschedule(ctx context.Context, message store.OutboxMessage, now time.Time, cause error) error {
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
