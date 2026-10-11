package processing

import (
	"context"
	"encoding/json"
	"os"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/rabbitmq/amqp091-go"
	"github.com/stretchr/testify/require"
)

func TestProcessEventJSONUsesStableKeys(t *testing.T) {
	event := ProcessEvent{
		EventType:   "document.process",
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	}
	body, err := json.Marshal(event)
	require.NoError(t, err)
	require.JSONEq(t, `{"event_type":"document.process","version":1,"task_id":"`+event.TaskID.String()+`","document_id":"`+event.DocumentID.String()+`","tenant_id":"`+event.TenantID.String()+`","storage_path":"/uploads/a.pdf"}`, string(body))
}

func TestEmbedEventJSONUsesStableKeys(t *testing.T) {
	event := EmbedEvent{
		EventType:  EmbedEventType,
		Version:    1,
		TaskID:     uuid.New(),
		DocumentID: uuid.New(),
		TenantID:   uuid.New(),
	}
	body, err := json.Marshal(event)
	require.NoError(t, err)
	require.JSONEq(t, `{"event_type":"document.embed","version":1,"task_id":"`+event.TaskID.String()+`","document_id":"`+event.DocumentID.String()+`","tenant_id":"`+event.TenantID.String()+`"}`, string(body))
}

func TestWaitForConfirmationSkipsEarlierDeliveryTags(t *testing.T) {
	confirmations := make(chan amqp091.Confirmation, 2)
	confirmations <- amqp091.Confirmation{DeliveryTag: 1, Ack: true}
	confirmations <- amqp091.Confirmation{DeliveryTag: 2, Ack: true}

	err := waitForConfirmation(context.Background(), confirmations, 2)
	require.NoError(t, err)
}

func TestWaitForConfirmationReturnsContextError(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()

	err := waitForConfirmation(ctx, make(chan amqp091.Confirmation), 1)
	require.ErrorIs(t, err, context.DeadlineExceeded)
}

func TestPublishDocumentProcessHonorsContextWhileWaitingForPublishSlot(t *testing.T) {
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	publisher := &rabbitPublisher{publishSlots: make(chan struct{})}

	err := publisher.PublishDocumentProcess(ctx, ProcessEvent{EventType: "document.process"})
	require.ErrorIs(t, err, context.DeadlineExceeded)
}

func TestRabbitPublisherPingRejectsClosedPublisher(t *testing.T) {
	publisher := &rabbitPublisher{publishSlots: make(chan struct{}, 1)}

	err := publisher.Ping(context.Background())

	require.Error(t, err)
}

func TestRabbitPublisherPingHonorsCanceledContext(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	publisher := &rabbitPublisher{publishSlots: make(chan struct{}, 1)}

	err := publisher.Ping(ctx)

	require.ErrorIs(t, err, context.Canceled)
}

func rabbitURL() string {
	if value := os.Getenv("RABBITMQ_URL"); value != "" {
		return value
	}
	return "amqp://rag:rag@localhost:5672/"
}

func requireRabbitMQ(t *testing.T) string {
	t.Helper()
	conn, err := amqp091.Dial(rabbitURL())
	if err != nil {
		t.Skipf("RabbitMQ unavailable: %v", err)
	}
	require.NoError(t, conn.Close())
	return rabbitURL()
}

func newTestTopology(t *testing.T) (string, string, string, string, string, string, string) {
	t.Helper()
	return "rag.events.test." + uuid.New().String(),
		"document-processing.test." + uuid.New().String(),
		"document.process",
		"document-chunking.test." + uuid.New().String(),
		"document.chunk",
		"document-embedding.test." + uuid.New().String(),
		"document.embed"
}

func newTestPublisherConfig(url, exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey string) RabbitPublisherConfig {
	return RabbitPublisherConfig{
		URL:               url,
		Exchange:          exchange,
		ProcessQueue:      processQueue,
		ProcessRoutingKey: processRoutingKey,
		ChunkQueue:        chunkQueue,
		ChunkRoutingKey:   chunkRoutingKey,
		EmbedQueue:        embedQueue,
		EmbedRoutingKey:   embedRoutingKey,
	}
}

func mustJSON(t *testing.T, event ProcessEvent) string {
	t.Helper()
	body, err := json.Marshal(event)
	require.NoError(t, err)
	return string(body)
}

func mustChunkJSON(t *testing.T, event ChunkEvent) string {
	t.Helper()
	body, err := json.Marshal(event)
	require.NoError(t, err)
	return string(body)
}

func mustEmbedJSON(t *testing.T, event EmbedEvent) string {
	t.Helper()
	body, err := json.Marshal(event)
	require.NoError(t, err)
	return string(body)
}

func TestNewRabbitPublisherDeclaresDurableTopologyAndPublishesPersistently(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), newTestPublisherConfig(url, exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey))
	require.NoError(t, err)
	closer, ok := publisher.(interface{ Close() error })
	require.True(t, ok)
	t.Cleanup(func() { _ = closer.Close() })

	conn, err := amqp091.Dial(url)
	require.NoError(t, err)
	t.Cleanup(func() { _ = conn.Close() })
	channel, err := conn.Channel()
	require.NoError(t, err)
	t.Cleanup(func() { _ = channel.Close() })

	err = channel.ExchangeDeclarePassive(exchange, "direct", true, false, false, false, nil)
	require.NoError(t, err)
	_, err = channel.QueueDeclarePassive(processQueue, true, false, false, false, nil)
	require.NoError(t, err)
	_, err = channel.QueueDeclarePassive(chunkQueue, true, false, false, false, nil)
	require.NoError(t, err)
	_, err = channel.QueueDeclarePassive(embedQueue, true, false, false, false, nil)
	require.NoError(t, err)

	processEvent := ProcessEvent{
		EventType:   processRoutingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	}
	require.NoError(t, publisher.PublishDocumentProcess(context.Background(), processEvent))

	chunkEvent := ChunkEvent{
		EventType:  chunkRoutingKey,
		Version:    1,
		TaskID:     uuid.New(),
		DocumentID: uuid.New(),
		TenantID:   uuid.New(),
	}
	require.NoError(t, publisher.PublishDocumentChunk(context.Background(), chunkEvent))

	embedEvent := EmbedEvent{
		EventType:  embedRoutingKey,
		Version:    1,
		TaskID:     uuid.New(),
		DocumentID: uuid.New(),
		TenantID:   uuid.New(),
	}
	require.NoError(t, publisher.PublishDocumentEmbed(context.Background(), embedEvent))

	processDeliveries, err := channel.Consume(processQueue, "", true, false, false, false, nil)
	require.NoError(t, err)
	select {
	case delivery := <-processDeliveries:
		require.Equal(t, uint8(amqp091.Persistent), delivery.DeliveryMode)
		require.Equal(t, "application/json", delivery.ContentType)
		require.JSONEq(t, mustJSON(t, processEvent), string(delivery.Body))
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for published process event")
	}

	chunkDeliveries, err := channel.Consume(chunkQueue, "", true, false, false, false, nil)
	require.NoError(t, err)
	select {
	case delivery := <-chunkDeliveries:
		require.Equal(t, uint8(amqp091.Persistent), delivery.DeliveryMode)
		require.Equal(t, "application/json", delivery.ContentType)
		require.JSONEq(t, mustChunkJSON(t, chunkEvent), string(delivery.Body))
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for published chunk event")
	}

	embedDeliveries, err := channel.Consume(embedQueue, "", true, false, false, false, nil)
	require.NoError(t, err)
	select {
	case delivery := <-embedDeliveries:
		require.Equal(t, uint8(amqp091.Persistent), delivery.DeliveryMode)
		require.Equal(t, "application/json", delivery.ContentType)
		require.JSONEq(t, mustEmbedJSON(t, embedEvent), string(delivery.Body))
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for published embed event")
	}
}

func TestEnsureConnectedRejectsClosedPublisher(t *testing.T) {
	publisher := &rabbitPublisher{publishSlots: make(chan struct{}, 1)}

	err := publisher.ensureConnected(context.Background())

	require.Error(t, err)
}

func TestPublishDocumentProcessReturnsErrorWhenRecoveryFails(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), newTestPublisherConfig(url, exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey))
	require.NoError(t, err)
	closer, ok := publisher.(interface{ Close() error })
	require.True(t, ok)
	t.Cleanup(func() { _ = closer.Close() })
	rabbitPublisher := publisher.(*rabbitPublisher)
	require.NoError(t, rabbitPublisher.connection.Close())
	rabbitPublisher.url = "amqp://rag:rag@localhost:1/"

	event := ProcessEvent{
		EventType:   processRoutingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	}
	require.Error(t, publisher.PublishDocumentProcess(context.Background(), event))
	require.Error(t, publisher.PublishDocumentProcess(context.Background(), event), "publish slot must be released after a failed recovery so later attempts are not blocked")
}

func TestRabbitPublisherDoesNotReopenAfterClose(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), newTestPublisherConfig(url, exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey))
	require.NoError(t, err)
	closer, ok := publisher.(interface{ Close() error })
	require.True(t, ok)
	require.NoError(t, closer.Close())

	err = publisher.PublishDocumentProcess(context.Background(), ProcessEvent{
		EventType:   processRoutingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	})
	require.ErrorContains(t, err, "closed")
}

func TestRabbitPublisherPingReopensAfterConnectionClose(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), newTestPublisherConfig(url, exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey))
	require.NoError(t, err)
	closer, ok := publisher.(interface{ Close() error })
	require.True(t, ok)
	t.Cleanup(func() { _ = closer.Close() })
	rabbitPublisher := publisher.(*rabbitPublisher)
	require.NoError(t, rabbitPublisher.connection.Close())

	require.NoError(t, publisher.Ping(context.Background()))
}

func TestRabbitPublisherRepublishesAfterConnectionClose(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), newTestPublisherConfig(url, exchange, processQueue, processRoutingKey, chunkQueue, chunkRoutingKey, embedQueue, embedRoutingKey))
	require.NoError(t, err)
	closer, ok := publisher.(interface{ Close() error })
	require.True(t, ok)
	t.Cleanup(func() { _ = closer.Close() })

	first := ProcessEvent{
		EventType:   processRoutingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	}
	require.NoError(t, publisher.PublishDocumentProcess(context.Background(), first))

	rabbitPublisher := publisher.(*rabbitPublisher)
	require.NoError(t, rabbitPublisher.connection.Close())

	require.Eventually(t, func() bool {
		conn, err := amqp091.Dial(url)
		if err != nil {
			return false
		}
		return conn.Close() == nil
	}, 5*time.Second, 100*time.Millisecond, "RabbitMQ did not accept a new connection")

	second := ProcessEvent{
		EventType:   processRoutingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/b.pdf",
	}
	require.NoError(t, publisher.PublishDocumentProcess(context.Background(), second))

	conn, err := amqp091.Dial(url)
	require.NoError(t, err)
	t.Cleanup(func() { _ = conn.Close() })
	channel, err := conn.Channel()
	require.NoError(t, err)
	t.Cleanup(func() { _ = channel.Close() })

	deliveries, err := channel.Consume(processQueue, "", true, false, false, false, nil)
	require.NoError(t, err)
	for _, expected := range []ProcessEvent{first, second} {
		select {
		case delivery := <-deliveries:
			require.Equal(t, uint8(amqp091.Persistent), delivery.DeliveryMode)
			require.Equal(t, "application/json", delivery.ContentType)
			require.JSONEq(t, mustJSON(t, expected), string(delivery.Body))
		case <-time.After(5 * time.Second):
			t.Fatal("timed out waiting for republished event")
		}
	}
}
