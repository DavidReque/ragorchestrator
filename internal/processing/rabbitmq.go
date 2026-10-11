package processing

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sync"

	"github.com/rabbitmq/amqp091-go"
)

type rabbitPublisher struct {
	publishSlots      chan struct{}
	stateMu           sync.Mutex
	url               string
	connection        *amqp091.Connection
	channel           *amqp091.Channel
	exchange          string
	processQueue      string
	processRoutingKey string
	chunkQueue        string
	chunkRoutingKey   string
	embedQueue        string
	embedRoutingKey   string
	confirmations     <-chan amqp091.Confirmation
	closed            bool
}

var _ Publisher = (*rabbitPublisher)(nil)

func openRabbitTopology(ctx context.Context, cfg RabbitPublisherConfig) (*amqp091.Connection, *amqp091.Channel, <-chan amqp091.Confirmation, error) {
	connection, err := amqp091.Dial(cfg.URL)
	if err != nil {
		return nil, nil, nil, fmt.Errorf("dial RabbitMQ: %w", err)
	}

	channel, err := connection.Channel()
	if err != nil {
		_ = connection.Close()
		return nil, nil, nil, fmt.Errorf("open RabbitMQ channel: %w", err)
	}
	closeResources := func() {
		_ = channel.Close()
		_ = connection.Close()
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if err := channel.Confirm(false); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("enable RabbitMQ publisher confirms: %w", err)
	}
	confirmations := channel.NotifyPublish(make(chan amqp091.Confirmation, 1))

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if err := channel.ExchangeDeclare(cfg.Exchange, "direct", true, false, false, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("declare RabbitMQ exchange %q: %w", cfg.Exchange, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if _, err := channel.QueueDeclare(cfg.ProcessQueue, true, false, false, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("declare RabbitMQ queue %q: %w", cfg.ProcessQueue, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if err := channel.QueueBind(cfg.ProcessQueue, cfg.ProcessRoutingKey, cfg.Exchange, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("bind RabbitMQ queue %q: %w", cfg.ProcessQueue, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if _, err := channel.QueueDeclare(cfg.ChunkQueue, true, false, false, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("declare RabbitMQ queue %q: %w", cfg.ChunkQueue, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if err := channel.QueueBind(cfg.ChunkQueue, cfg.ChunkRoutingKey, cfg.Exchange, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("bind RabbitMQ queue %q: %w", cfg.ChunkQueue, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if _, err := channel.QueueDeclare(cfg.EmbedQueue, true, false, false, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("declare RabbitMQ queue %q: %w", cfg.EmbedQueue, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, nil, nil, err
	}
	if err := channel.QueueBind(cfg.EmbedQueue, cfg.EmbedRoutingKey, cfg.Exchange, false, nil); err != nil {
		closeResources()
		return nil, nil, nil, fmt.Errorf("bind RabbitMQ queue %q: %w", cfg.EmbedQueue, err)
	}

	return connection, channel, confirmations, nil
}

func NewRabbitPublisher(ctx context.Context, cfg RabbitPublisherConfig) (Publisher, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}

	connection, channel, confirmations, err := openRabbitTopology(ctx, cfg)
	if err != nil {
		return nil, err
	}

	publishSlots := make(chan struct{}, 1)
	publishSlots <- struct{}{}
	return &rabbitPublisher{
		publishSlots:      publishSlots,
		url:               cfg.URL,
		connection:        connection,
		channel:           channel,
		exchange:          cfg.Exchange,
		processQueue:      cfg.ProcessQueue,
		processRoutingKey: cfg.ProcessRoutingKey,
		chunkQueue:        cfg.ChunkQueue,
		chunkRoutingKey:   cfg.ChunkRoutingKey,
		embedQueue:        cfg.EmbedQueue,
		embedRoutingKey:   cfg.EmbedRoutingKey,
		confirmations:     confirmations,
	}, nil
}

func (p *rabbitPublisher) Close() error {
	if p.publishSlots == nil {
		return nil
	}

	p.stateMu.Lock()
	p.closed = true
	channel := p.channel
	connection := p.connection
	p.channel = nil
	p.connection = nil
	p.confirmations = nil
	p.stateMu.Unlock()

	var firstErr error
	if channel != nil {
		if err := channel.Close(); err != nil {
			firstErr = err
		}
	}
	if connection != nil {
		if err := connection.Close(); err != nil && firstErr == nil {
			firstErr = err
		}
	}
	return firstErr
}

func (p *rabbitPublisher) topologyConfig() RabbitPublisherConfig {
	return RabbitPublisherConfig{
		URL:               p.url,
		Exchange:          p.exchange,
		ProcessQueue:      p.processQueue,
		ProcessRoutingKey: p.processRoutingKey,
		ChunkQueue:        p.chunkQueue,
		ChunkRoutingKey:   p.chunkRoutingKey,
		EmbedQueue:        p.embedQueue,
		EmbedRoutingKey:   p.embedRoutingKey,
	}
}

func (p *rabbitPublisher) ensureConnected(ctx context.Context) error {
	if p.publishSlots == nil {
		return errors.New("RabbitMQ publisher is closed")
	}

	p.stateMu.Lock()
	defer p.stateMu.Unlock()

	if p.closed || p.url == "" {
		return errors.New("RabbitMQ publisher is closed")
	}
	if p.connection != nil && p.channel != nil && !p.connection.IsClosed() && !p.channel.IsClosed() {
		return nil
	}

	connection, channel, confirmations, err := openRabbitTopology(ctx, p.topologyConfig())
	if err != nil {
		return err
	}

	staleChannel := p.channel
	staleConnection := p.connection
	p.connection = connection
	p.channel = channel
	p.confirmations = confirmations

	if staleChannel != nil {
		_ = staleChannel.Close()
	}
	if staleConnection != nil {
		_ = staleConnection.Close()
	}
	return nil
}

func (p *rabbitPublisher) Ping(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	return p.ensureConnected(ctx)
}

func waitForConfirmation(ctx context.Context, confirmations <-chan amqp091.Confirmation, deliveryTag uint64) error {
	for {
		select {
		case <-ctx.Done():
			return ctx.Err()
		case confirmation, ok := <-confirmations:
			if !ok {
				return errors.New("RabbitMQ publisher confirmations channel closed")
			}
			if confirmation.DeliveryTag < deliveryTag {
				continue
			}
			if confirmation.DeliveryTag != deliveryTag {
				return fmt.Errorf("RabbitMQ confirmation delivery tag %d skipped expected tag %d", confirmation.DeliveryTag, deliveryTag)
			}
			if !confirmation.Ack {
				return fmt.Errorf("RabbitMQ rejected published message delivery tag %d", confirmation.DeliveryTag)
			}
			return nil
		}
	}
}

func (p *rabbitPublisher) publish(ctx context.Context, routingKey, eventName string, body []byte) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	if p.publishSlots == nil {
		return errors.New("RabbitMQ publisher is closed")
	}
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-p.publishSlots:
	}

	if err := ctx.Err(); err != nil {
		p.publishSlots <- struct{}{}
		return err
	}
	if err := p.ensureConnected(ctx); err != nil {
		p.publishSlots <- struct{}{}
		return err
	}

	p.stateMu.Lock()
	channel := p.channel
	confirmations := p.confirmations
	p.stateMu.Unlock()
	if channel == nil || confirmations == nil {
		p.publishSlots <- struct{}{}
		return errors.New("RabbitMQ publisher is closed")
	}

	deliveryTag := channel.GetNextPublishSeqNo()
	err := channel.PublishWithContext(ctx, p.exchange, routingKey, false, false, amqp091.Publishing{
		ContentType:  "application/json",
		DeliveryMode: amqp091.Persistent,
		Body:         body,
	})
	if err != nil {
		p.publishSlots <- struct{}{}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return ctxErr
		}
		return fmt.Errorf("publish %s: %w", eventName, err)
	}

	err = waitForConfirmation(ctx, confirmations, deliveryTag)
	if ctxErr := ctx.Err(); ctxErr != nil {
		go func() {
			_ = waitForConfirmation(context.Background(), confirmations, deliveryTag)
			p.publishSlots <- struct{}{}
		}()
		return ctxErr
	}
	p.publishSlots <- struct{}{}
	return err
}

func (p *rabbitPublisher) PublishDocumentProcess(ctx context.Context, event ProcessEvent) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	body, err := json.Marshal(event)
	if err != nil {
		return fmt.Errorf("marshal document process event: %w", err)
	}

	return p.publish(ctx, p.processRoutingKey, "document process event", body)
}

func (p *rabbitPublisher) PublishDocumentChunk(ctx context.Context, event ChunkEvent) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	body, err := json.Marshal(event)
	if err != nil {
		return fmt.Errorf("marshal document chunk event: %w", err)
	}

	return p.publish(ctx, p.chunkRoutingKey, "document chunk event", body)
}

func (p *rabbitPublisher) PublishDocumentEmbed(ctx context.Context, event EmbedEvent) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	body, err := json.Marshal(event)
	if err != nil {
		return fmt.Errorf("marshal document embed event: %w", err)
	}

	return p.publish(ctx, p.embedRoutingKey, "document embed event", body)
}
