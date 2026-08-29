package queue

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

func newTestTopology(t *testing.T) (string, string, string) {
	t.Helper()
	return "rag.events.test." + uuid.New().String(), "document-processing.test." + uuid.New().String(), "document.process"
}

func mustJSON(t *testing.T, event ProcessEvent) string {
	t.Helper()
	body, err := json.Marshal(event)
	require.NoError(t, err)
	return string(body)
}

func TestNewRabbitPublisherDeclaresDurableTopologyAndPublishesPersistently(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, queue, routingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), url, exchange, queue, routingKey)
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
	_, err = channel.QueueDeclarePassive(queue, true, false, false, false, nil)
	require.NoError(t, err)

	event := ProcessEvent{
		EventType:   routingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	}
	require.NoError(t, publisher.PublishDocumentProcess(context.Background(), event))

	deliveries, err := channel.Consume(queue, "", true, false, false, false, nil)
	require.NoError(t, err)
	select {
	case delivery := <-deliveries:
		require.Equal(t, uint8(amqp091.Persistent), delivery.DeliveryMode)
		require.JSONEq(t, mustJSON(t, event), string(delivery.Body))
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for published event")
	}
}

func TestPublishDocumentProcessReturnsErrorAfterExternalConnectionClose(t *testing.T) {
	url := requireRabbitMQ(t)
	exchange, queue, routingKey := newTestTopology(t)
	publisher, err := NewRabbitPublisher(context.Background(), url, exchange, queue, routingKey)
	require.NoError(t, err)
	closer, ok := publisher.(interface{ Close() error })
	require.True(t, ok)
	t.Cleanup(func() { _ = closer.Close() })
	rabbitPublisher := publisher.(*rabbitPublisher)
	require.NoError(t, rabbitPublisher.connection.Close())

	err = publisher.PublishDocumentProcess(context.Background(), ProcessEvent{
		EventType:   routingKey,
		Version:     1,
		TaskID:      uuid.New(),
		DocumentID:  uuid.New(),
		TenantID:    uuid.New(),
		StoragePath: "/uploads/a.pdf",
	})
	require.Error(t, err)
}
