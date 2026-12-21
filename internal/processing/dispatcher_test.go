package processing

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"log/slog"
	"math"
	"strings"
	"testing"
	"time"

	"ragorchestrator/internal/store"

	"github.com/google/uuid"
	"github.com/stretchr/testify/require"
)

type fakeOutboxRepository struct {
	Messages         []store.OutboxMessage
	ClaimErr         error
	ClaimErrors      []error
	ClaimCalls       int
	ClaimedNow       time.Time
	ClaimedLease     time.Duration
	ClaimedBatchSize int
	Calls            *[]string
	PublishedID      uuid.UUID
	PublishedAt      time.Time
	MarkErr          error
	RescheduledID    uuid.UUID
	RescheduledAt    time.Time
	RescheduledError string
	RescheduleErr    error
	FailedID         uuid.UUID
	FailedNow        time.Time
	FailedMessage    string
	FailCalls        int
	FailErr          error
	OnClaim          func()
	TrackStaleCall   bool
	FailStaleCalls   int
	StaleBefore      time.Time
	StaleNow         time.Time
	StaleLimit       int
	FailStaleCount   int
	FailStaleErr     error
}

var _ store.OutboxRepository = (*fakeOutboxRepository)(nil)

func (f *fakeOutboxRepository) ClaimOutboxEvents(_ context.Context, now time.Time, lease time.Duration, limit int) ([]store.OutboxMessage, error) {
	f.ClaimCalls++
	f.ClaimedNow = now
	f.ClaimedLease = lease
	f.ClaimedBatchSize = limit
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "claim")
	}
	if f.OnClaim != nil {
		f.OnClaim()
	}
	if len(f.ClaimErrors) > 0 {
		err := f.ClaimErrors[0]
		f.ClaimErrors = f.ClaimErrors[1:]
		return nil, err
	}
	if f.ClaimErr != nil {
		return nil, f.ClaimErr
	}
	return append([]store.OutboxMessage(nil), f.Messages...), nil
}

func (f *fakeOutboxRepository) MarkOutboxPublished(_ context.Context, eventID uuid.UUID, publishedAt time.Time) error {
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "mark")
	}
	f.PublishedID = eventID
	f.PublishedAt = publishedAt
	return f.MarkErr
}

func (f *fakeOutboxRepository) RescheduleOutboxEvent(_ context.Context, eventID uuid.UUID, availableAt time.Time, lastError string) error {
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "reschedule")
	}
	f.RescheduledID = eventID
	f.RescheduledAt = availableAt
	f.RescheduledError = lastError
	return f.RescheduleErr
}

func (f *fakeOutboxRepository) FailOutboxEvent(_ context.Context, eventID uuid.UUID, now time.Time, message string) error {
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "fail")
	}
	f.FailCalls++
	f.FailedID = eventID
	f.FailedNow = now
	f.FailedMessage = message
	return f.FailErr
}

// FailStaleProcessingTasks is not implemented in the fakeOutboxRepository and will return an error if called.
func (f *fakeOutboxRepository) FailStaleProcessingTasks(_ context.Context, staleBefore, now time.Time, limit int) (int, error) {
	f.FailStaleCalls++
	f.StaleBefore = staleBefore
	f.StaleNow = now
	f.StaleLimit = limit
	if f.TrackStaleCall && f.Calls != nil {
		*f.Calls = append(*f.Calls, "fail-stale")
	}
	return f.FailStaleCount, f.FailStaleErr
}

type fakePublisher struct {
	Events      []ProcessEvent
	ChunkEvents []ChunkEvent
	EmbedEvents []EmbedEvent
	Err         error
	Calls       *[]string
	OnPublish   func()
}

var _ Publisher = (*fakePublisher)(nil)

func (f *fakePublisher) PublishDocumentProcess(_ context.Context, event ProcessEvent) error {
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "publish")
	}
	f.Events = append(f.Events, event)
	if f.OnPublish != nil {
		f.OnPublish()
	}
	return f.Err
}

func (f *fakePublisher) PublishDocumentChunk(_ context.Context, event ChunkEvent) error {
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "publish-chunk")
	}
	f.ChunkEvents = append(f.ChunkEvents, event)
	if f.OnPublish != nil {
		f.OnPublish()
	}
	return f.Err
}

func (f *fakePublisher) PublishDocumentEmbed(_ context.Context, event EmbedEvent) error {
	if f.Calls != nil {
		*f.Calls = append(*f.Calls, "publish-embed")
	}
	f.EmbedEvents = append(f.EmbedEvents, event)
	if f.OnPublish != nil {
		f.OnPublish()
	}
	return f.Err
}

func (*fakePublisher) Ping(context.Context) error { return nil }

func messageWithValidProcessEvent(t *testing.T, attempts int) store.OutboxMessage {
	t.Helper()
	event := ProcessEvent{
		EventType:   "document.process",
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/document.pdf",
	}
	payload, err := json.Marshal(event)
	require.NoError(t, err)
	return store.OutboxMessage{
		ID:        uuid.New(),
		TaskID:    event.TaskID,
		EventType: event.EventType,
		Payload:   payload,
		Attempts:  attempts,
	}
}

func messageWithValidChunkEvent(t *testing.T, attempts int) store.OutboxMessage {
	t.Helper()
	event := ChunkEvent{
		EventType:  "document.chunk",
		Version:    1,
		TaskID:     uuid.New(),
		DocumentID: uuid.New(),
		TenantID:   uuid.New(),
	}
	payload, err := json.Marshal(event)
	require.NoError(t, err)
	return store.OutboxMessage{
		ID:        uuid.New(),
		TaskID:    event.TaskID,
		EventType: event.EventType,
		Payload:   payload,
		Attempts:  attempts,
	}
}

func messageWithValidEmbedEvent(t *testing.T, attempts int) store.OutboxMessage {
	t.Helper()
	event := EmbedEvent{
		EventType:  "document.embed",
		Version:    1,
		TaskID:     uuid.New(),
		DocumentID: uuid.New(),
		TenantID:   uuid.New(),
	}
	payload, err := json.Marshal(event)
	require.NoError(t, err)
	return store.OutboxMessage{
		ID:        uuid.New(),
		TaskID:    event.TaskID,
		EventType: event.EventType,
		Payload:   payload,
		Attempts:  attempts,
	}
}

func newTestDispatcher(repo store.OutboxRepository, publisher Publisher) *Dispatcher {
	return newTestDispatcherWithPollInterval(repo, publisher, time.Millisecond)
}

func newTestDispatcherWithPollInterval(repo store.OutboxRepository, publisher Publisher, pollInterval time.Duration) *Dispatcher {
	dispatcher, err := NewDispatcher(repo, publisher, Config{
		PollInterval: pollInterval,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return time.Unix(100, 0) },
	})
	if err != nil {
		panic(err)
	}
	return dispatcher
}

func TestDispatchBatchPublishesAndMarksEvent(t *testing.T) {
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{messageWithValidProcessEvent(t, 1)}}
	publisher := &fakePublisher{}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Len(t, publisher.Events, 1)
	require.Equal(t, repo.Messages[0].TaskID, publisher.Events[0].TaskID)
	require.Equal(t, repo.Messages[0].ID, repo.PublishedID)
	require.Equal(t, time.Unix(100, 0), repo.PublishedAt)
	require.Equal(t, time.Unix(100, 0), repo.ClaimedNow)
	require.Equal(t, time.Second, repo.ClaimedLease)
	require.Equal(t, 10, repo.ClaimedBatchSize)
}

func TestDispatchBatchPublishesBeforeMarking(t *testing.T) {
	calls := []string{}
	repo := &fakeOutboxRepository{
		Messages: []store.OutboxMessage{messageWithValidProcessEvent(t, 1)},
		Calls:    &calls,
	}
	publisher := &fakePublisher{Calls: &calls}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Equal(t, []string{"claim", "publish", "mark"}, calls)
}

func TestDispatchBatchFailsStaleProcessingTasksBeforeClaiming(t *testing.T) {
	calls := []string{}
	repo := &fakeOutboxRepository{
		Messages:       []store.OutboxMessage{messageWithValidProcessEvent(t, 1)},
		Calls:          &calls,
		TrackStaleCall: true,
	}
	publisher := &fakePublisher{Calls: &calls}
	dispatcher := newTestDispatcher(repo, publisher)

	now := time.Unix(100, 0)
	require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
	require.Equal(t, []string{"fail-stale", "claim", "publish", "mark"}, calls)
	require.Equal(t, 1, repo.FailStaleCalls)
	require.Equal(t, now.Add(-5*time.Minute), repo.StaleBefore)
	require.Equal(t, now, repo.StaleNow)
	require.Equal(t, 10, repo.StaleLimit)
}

func TestDispatchBatchContinuesClaimingWhenFailStaleTasksErrors(t *testing.T) {
	staleErr := errors.New("stale query failed")
	repo := &fakeOutboxRepository{
		Messages:     []store.OutboxMessage{messageWithValidProcessEvent(t, 1)},
		FailStaleErr: staleErr,
	}
	publisher := &fakePublisher{}
	dispatcher := newTestDispatcher(repo, publisher)

	err := dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0))
	require.ErrorIs(t, err, staleErr)
	require.Len(t, publisher.Events, 1)
	require.Equal(t, repo.Messages[0].ID, repo.PublishedID)
}

func TestDispatchBatchPublishesChunkEventAndMarksEvent(t *testing.T) {
	calls := []string{}
	message := messageWithValidChunkEvent(t, 1)
	repo := &fakeOutboxRepository{
		Messages: []store.OutboxMessage{message},
		Calls:    &calls,
	}
	publisher := &fakePublisher{Calls: &calls}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Len(t, publisher.ChunkEvents, 1)
	require.Empty(t, publisher.Events)
	require.Equal(t, message.TaskID, publisher.ChunkEvents[0].TaskID)
	require.Equal(t, message.ID, repo.PublishedID)
	require.Equal(t, time.Unix(100, 0), repo.PublishedAt)
	require.Equal(t, []string{"claim", "publish-chunk", "mark"}, calls)
}

func TestDispatchBatchPublishesEmbedEventAndMarksEvent(t *testing.T) {
	calls := []string{}
	message := messageWithValidEmbedEvent(t, 1)
	repo := &fakeOutboxRepository{
		Messages: []store.OutboxMessage{message},
		Calls:    &calls,
	}
	publisher := &fakePublisher{Calls: &calls}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Len(t, publisher.EmbedEvents, 1)
	require.Empty(t, publisher.Events)
	require.Empty(t, publisher.ChunkEvents)
	require.Equal(t, message.TaskID, publisher.EmbedEvents[0].TaskID)
	require.Equal(t, message.ID, repo.PublishedID)
	require.Equal(t, time.Unix(100, 0), repo.PublishedAt)
	require.Equal(t, []string{"claim", "publish-embed", "mark"}, calls)
}

func TestDispatchBatchReschedulesPublicationFailure(t *testing.T) {
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{messageWithValidProcessEvent(t, 2)}}
	publisher := &fakePublisher{Err: errors.New(strings.Repeat("x", 2048))}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Equal(t, uuid.Nil, repo.PublishedID)
	require.Equal(t, repo.Messages[0].ID, repo.RescheduledID)
	require.Equal(t, time.Unix(102, 0), repo.RescheduledAt)
	require.Len(t, []rune(repo.RescheduledError), 1024)
}

func TestDispatchBatchFailsMalformedPayloadPermanently(t *testing.T) {
	now := time.Unix(100, 0)
	message := store.OutboxMessage{
		ID:        uuid.New(),
		EventType: ProcessEventType,
		Payload:   []byte("{"),
		Attempts:  1,
	}
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{message}}
	metrics := &fakeDispatcherMetrics{}
	dispatcher, err := NewDispatcher(repo, &fakePublisher{}, Config{
		PollInterval: time.Millisecond,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return now },
		Metrics:      metrics,
	})
	require.NoError(t, err)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
	require.Equal(t, uuid.Nil, repo.PublishedID)
	require.Equal(t, uuid.Nil, repo.RescheduledID)
	require.Equal(t, 1, repo.FailCalls)
	require.Equal(t, message.ID, repo.FailedID)
	require.Equal(t, now, repo.FailedNow)
	require.NotEmpty(t, repo.FailedMessage)
	require.Equal(t, []recordedOutboxEvent{{eventType: ProcessEventType, outcome: "failed"}}, metrics.outboxEvents)
}

func TestDispatchBatchStillReschedulesPublishFailure(t *testing.T) {
	now := time.Unix(100, 0)
	message := messageWithValidProcessEvent(t, 2)
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{message}}
	metrics := &fakeDispatcherMetrics{}
	dispatcher, err := NewDispatcher(repo, &fakePublisher{Err: errors.New("broker unavailable")}, Config{
		PollInterval: time.Millisecond,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return now },
		Metrics:      metrics,
	})
	require.NoError(t, err)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
	require.Equal(t, uuid.Nil, repo.PublishedID)
	require.Equal(t, 0, repo.FailCalls)
	require.Equal(t, uuid.Nil, repo.FailedID)
	require.Equal(t, message.ID, repo.RescheduledID)
	require.Equal(t, time.Unix(102, 0), repo.RescheduledAt)
	require.Equal(t, []recordedOutboxEvent{{eventType: ProcessEventType, outcome: "retry"}}, metrics.outboxEvents)
}

func TestDispatchBatchFailsPayloadWithWrongEventTypePermanently(t *testing.T) {
	now := time.Unix(100, 0)
	message := messageWithValidProcessEvent(t, 1)
	message.EventType = "document.other"
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{message}}
	metrics := &fakeDispatcherMetrics{}
	dispatcher, err := NewDispatcher(repo, &fakePublisher{}, Config{
		PollInterval: time.Millisecond,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return now },
		Metrics:      metrics,
	})
	require.NoError(t, err)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
	require.Equal(t, uuid.Nil, repo.PublishedID)
	require.Equal(t, uuid.Nil, repo.RescheduledID)
	require.Equal(t, 1, repo.FailCalls)
	require.Equal(t, message.ID, repo.FailedID)
	require.Contains(t, repo.FailedMessage, "event type")
	require.Equal(t, []recordedOutboxEvent{{eventType: "document.other", outcome: "failed"}}, metrics.outboxEvents)
}

func TestDispatchBatchFailsPayloadEventTypeMismatchPermanently(t *testing.T) {
	now := time.Unix(100, 0)
	message := messageWithValidProcessEvent(t, 1)
	event := ProcessEvent{EventType: "document.other", Version: 1, TaskID: message.TaskID}
	payload, err := json.Marshal(event)
	require.NoError(t, err)
	message.Payload = payload
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{message}}
	metrics := &fakeDispatcherMetrics{}
	dispatcher, err := NewDispatcher(repo, &fakePublisher{}, Config{
		PollInterval: time.Millisecond,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return now },
		Metrics:      metrics,
	})
	require.NoError(t, err)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
	require.Equal(t, uuid.Nil, repo.PublishedID)
	require.Equal(t, uuid.Nil, repo.RescheduledID)
	require.Equal(t, 1, repo.FailCalls)
	require.Equal(t, message.ID, repo.FailedID)
	require.Equal(t, now, repo.FailedNow)
	require.Contains(t, repo.FailedMessage, `event type "document.other" does not match row type "document.process"`)
	require.Equal(t, []recordedOutboxEvent{{eventType: ProcessEventType, outcome: "failed"}}, metrics.outboxEvents)
}

func TestDispatchBatchReschedulesMarkFailure(t *testing.T) {
	repo := &fakeOutboxRepository{
		Messages: []store.OutboxMessage{messageWithValidProcessEvent(t, 1)},
		MarkErr:  errors.New("database unavailable"),
	}
	publisher := &fakePublisher{}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Len(t, publisher.Events, 1)
	require.Equal(t, repo.Messages[0].ID, repo.PublishedID)
	require.Equal(t, repo.Messages[0].ID, repo.RescheduledID)
	require.Contains(t, repo.RescheduledError, "database unavailable")
}

func TestDispatchBatchReturnsRescheduleFailure(t *testing.T) {
	rescheduleErr := errors.New("reschedule unavailable")
	repo := &fakeOutboxRepository{
		Messages:      []store.OutboxMessage{messageWithValidProcessEvent(t, 1)},
		RescheduleErr: rescheduleErr,
	}
	dispatcher := newTestDispatcher(repo, &fakePublisher{Err: errors.New("publish unavailable")})

	require.ErrorIs(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)), rescheduleErr)
}

func TestRunStopsWhenContextIsCanceled(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	dispatcher := newTestDispatcher(&fakeOutboxRepository{}, &fakePublisher{})

	require.NoError(t, dispatcher.Run(ctx))
}

func TestRunDoesNotClaimAfterCancellationDuringCurrentBatch(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	repo := &fakeOutboxRepository{OnClaim: cancel}
	dispatcher := newTestDispatcher(repo, &fakePublisher{})

	require.NoError(t, dispatcher.Run(ctx))
	require.Equal(t, 1, repo.ClaimCalls)
}

func TestRunDispatchesImmediatelyOnStart(t *testing.T) {
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{messageWithValidProcessEvent(t, 1)}}
	published := make(chan struct{})
	publisher := &fakePublisher{OnPublish: func() { close(published) }}
	dispatcher := newTestDispatcherWithPollInterval(repo, publisher, time.Hour)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- dispatcher.Run(ctx) }()

	select {
	case <-published:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not dispatch a batch immediately on start")
	}
	cancel()
	select {
	case err := <-done:
		require.NoError(t, err)
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not return after cancellation")
	}
	require.Equal(t, 1, repo.ClaimCalls)
	require.Len(t, publisher.Events, 1)
}

func TestRunReturnsWhenCanceledWhileWaitingOnPollTimer(t *testing.T) {
	claimed := make(chan struct{}, 1)
	repo := &fakeOutboxRepository{OnClaim: func() {
		select {
		case claimed <- struct{}{}:
		default:
		}
	}}
	dispatcher := newTestDispatcherWithPollInterval(repo, &fakePublisher{}, time.Hour)

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	done := make(chan error, 1)
	go func() { done <- dispatcher.Run(ctx) }()

	select {
	case <-claimed:
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not perform the initial claim")
	}
	cancel()
	select {
	case err := <-done:
		require.NoError(t, err)
	case <-time.After(5 * time.Second):
		t.Fatal("Run did not return while waiting on the poll timer")
	}
	require.Equal(t, 1, repo.ClaimCalls)
}

func TestRunContinuesAfterPollingError(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var repo *fakeOutboxRepository
	repo = &fakeOutboxRepository{
		ClaimErrors: []error{errors.New("database unavailable")},
		OnClaim: func() {
			if repo.ClaimCalls == 2 {
				cancel()
			}
		},
	}
	dispatcher := newTestDispatcher(repo, &fakePublisher{})

	require.NoError(t, dispatcher.Run(ctx))
	require.Equal(t, 2, repo.ClaimCalls)
}

func TestRunLogsPollingError(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var buf bytes.Buffer
	var repo *fakeOutboxRepository
	repo = &fakeOutboxRepository{
		ClaimErrors: []error{errors.New("database unavailable")},
		OnClaim: func() {
			if repo.ClaimCalls == 2 {
				cancel()
			}
		},
	}
	dispatcher, err := NewDispatcher(repo, &fakePublisher{}, Config{
		PollInterval: time.Millisecond,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return time.Unix(100, 0) },
		Logger:       slog.New(slog.NewJSONHandler(&buf, nil)),
	})
	require.NoError(t, err)

	require.NoError(t, dispatcher.Run(ctx))
	require.Equal(t, 2, repo.ClaimCalls)

	var entry map[string]any
	require.NoError(t, json.Unmarshal(buf.Bytes(), &entry))
	require.Equal(t, "outbox_dispatch_failed", entry["msg"])
	require.Equal(t, "database unavailable", entry["error"])
}

func TestBackoffDoublesAndCaps(t *testing.T) {
	dispatcher := newTestDispatcher(&fakeOutboxRepository{}, &fakePublisher{})
	require.Equal(t, time.Second, dispatcher.retryDelay(1))
	require.Equal(t, 2*time.Second, dispatcher.retryDelay(2))
	require.Equal(t, time.Minute, dispatcher.retryDelay(20))
}

func TestBackoffDoesNotOverflowForHugeAttemptCount(t *testing.T) {
	dispatcher := newTestDispatcher(&fakeOutboxRepository{}, &fakePublisher{})
	require.Equal(t, time.Minute, dispatcher.retryDelay(int(^uint(0)>>1)))
}

func TestDispatchBatchCapsDelayForMaxAttemptCount(t *testing.T) {
	message := messageWithValidProcessEvent(t, math.MaxInt)
	repo := &fakeOutboxRepository{Messages: []store.OutboxMessage{message}}
	publisher := &fakePublisher{Err: errors.New("publish unavailable")}
	dispatcher := newTestDispatcher(repo, publisher)

	require.NoError(t, dispatcher.dispatchBatch(context.Background(), time.Unix(100, 0)))
	require.Equal(t, message.ID, repo.RescheduledID)
	require.Equal(t, time.Unix(160, 0), repo.RescheduledAt)
}

func TestNewDispatcherValidatesConfig(t *testing.T) {
	valid := Config{
		PollInterval: time.Second,
		BatchSize:    1,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        time.Now,
	}
	tests := []struct {
		name string
		edit func(*Config)
	}{
		{name: "batch size", edit: func(cfg *Config) { cfg.BatchSize = 0 }},
		{name: "poll interval", edit: func(cfg *Config) { cfg.PollInterval = 0 }},
		{name: "lease", edit: func(cfg *Config) { cfg.Lease = 0 }},
		{name: "retry base", edit: func(cfg *Config) { cfg.RetryBase = 0 }},
		{name: "retry max", edit: func(cfg *Config) { cfg.RetryMax = time.Millisecond }},
		{name: "negative task processing timeout", edit: func(cfg *Config) { cfg.TaskProcessingTimeout = -time.Second }},
		{name: "clock", edit: func(cfg *Config) { cfg.Clock = nil }},
	}

	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			cfg := valid
			test.edit(&cfg)
			_, err := NewDispatcher(&fakeOutboxRepository{}, &fakePublisher{}, cfg)
			require.Error(t, err)
		})
	}
}

func TestNewDispatcherDefaultsNilLogger(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	var repo *fakeOutboxRepository
	repo = &fakeOutboxRepository{
		ClaimErrors: []error{errors.New("database unavailable")},
		OnClaim: func() {
			if repo.ClaimCalls == 2 {
				cancel()
			}
		},
	}

	dispatcher, err := NewDispatcher(repo, &fakePublisher{}, Config{
		PollInterval: time.Millisecond,
		BatchSize:    10,
		Lease:        time.Second,
		RetryBase:    time.Second,
		RetryMax:     time.Minute,
		Clock:        func() time.Time { return time.Unix(100, 0) },
	})
	require.NoError(t, err)

	require.NotPanics(t, func() {
		require.NoError(t, dispatcher.Run(ctx))
	})
	require.Equal(t, 2, repo.ClaimCalls)
}

func TestNewDispatcherRejectsNegativeTaskProcessingTimeout(t *testing.T) {
	_, err := NewDispatcher(&fakeOutboxRepository{}, &fakePublisher{}, Config{
		PollInterval:          time.Second,
		BatchSize:             1,
		Lease:                 time.Second,
		RetryBase:             time.Second,
		RetryMax:              time.Minute,
		TaskProcessingTimeout: -time.Second,
		Clock:                 time.Now,
	})
	require.ErrorContains(t, err, "task processing timeout must not be negative")
}

type recordedOutboxEvent struct {
	eventType string
	outcome   string
}

type fakeDispatcherMetrics struct {
	outboxEvents     []recordedOutboxEvent
	staleTasksFailed []int64
}

var _ Metrics = (*fakeDispatcherMetrics)(nil)

func (f *fakeDispatcherMetrics) IncOutboxEvent(eventType, outcome string) {
	f.outboxEvents = append(f.outboxEvents, recordedOutboxEvent{eventType: eventType, outcome: outcome})
}

func (f *fakeDispatcherMetrics) AddStaleTasksFailed(count int64) {
	f.staleTasksFailed = append(f.staleTasksFailed, count)
}

func TestDispatcherRecordsMetrics(t *testing.T) {
	now := time.Unix(100, 0)

	t.Run("records stale tasks failed and published outbox event", func(t *testing.T) {
		message := messageWithValidProcessEvent(t, 0)
		repo := &fakeOutboxRepository{
			FailStaleCount: 2,
			Messages:       []store.OutboxMessage{message},
		}
		publisher := &fakePublisher{}
		metrics := &fakeDispatcherMetrics{}

		dispatcher, err := NewDispatcher(repo, publisher, Config{
			PollInterval: time.Second,
			BatchSize:    10,
			Lease:        time.Second,
			RetryBase:    time.Second,
			RetryMax:     time.Minute,
			Clock:        func() time.Time { return now },
			Metrics:      metrics,
		})
		require.NoError(t, err)

		require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
		require.Equal(t, []int64{2}, metrics.staleTasksFailed)
		require.Equal(t, []recordedOutboxEvent{{eventType: ProcessEventType, outcome: "published"}}, metrics.outboxEvents)
	})

	t.Run("skips zero stale count and records retry on publish failure", func(t *testing.T) {
		message := messageWithValidProcessEvent(t, 1)
		repo := &fakeOutboxRepository{
			FailStaleCount: 0,
			Messages:       []store.OutboxMessage{message},
		}
		publisher := &fakePublisher{Err: errors.New("broker down")}
		metrics := &fakeDispatcherMetrics{}

		dispatcher, err := NewDispatcher(repo, publisher, Config{
			PollInterval: time.Second,
			BatchSize:    10,
			Lease:        time.Second,
			RetryBase:    time.Second,
			RetryMax:     time.Minute,
			Clock:        func() time.Time { return now },
			Metrics:      metrics,
		})
		require.NoError(t, err)

		require.NoError(t, dispatcher.dispatchBatch(context.Background(), now))
		require.Empty(t, metrics.staleTasksFailed)
		require.Equal(t, []recordedOutboxEvent{{eventType: ProcessEventType, outcome: "retry"}}, metrics.outboxEvents)
	})
}
