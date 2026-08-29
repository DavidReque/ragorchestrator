package queue

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sync"

	"github.com/rabbitmq/amqp091-go"
)

type rabbitPublisher struct {
	publishSlots  chan struct{}
	stateMu       sync.Mutex
	connection    *amqp091.Connection
	channel       *amqp091.Channel
	exchange      string
	queue         string
	routingKey    string
	confirmations <-chan amqp091.Confirmation
}

var _ Publisher = (*rabbitPublisher)(nil)

func NewRabbitPublisher(ctx context.Context, url, exchange, queue, routingKey string) (Publisher, error) {
	if err := ctx.Err(); err != nil {
		return nil, err
	}

	connection, err := amqp091.Dial(url)
	if err != nil {
		return nil, fmt.Errorf("dial RabbitMQ: %w", err)
	}

	channel, err := connection.Channel()
	if err != nil {
		_ = connection.Close()
		return nil, fmt.Errorf("open RabbitMQ channel: %w", err)
	}
	closeResources := func() {
		_ = channel.Close()
		_ = connection.Close()
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, err
	}
	if err := channel.Confirm(false); err != nil {
		closeResources()
		return nil, fmt.Errorf("enable RabbitMQ publisher confirms: %w", err)
	}
	confirmations := channel.NotifyPublish(make(chan amqp091.Confirmation, 1))

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, err
	}
	if err := channel.ExchangeDeclare(exchange, "direct", true, false, false, false, nil); err != nil {
		closeResources()
		return nil, fmt.Errorf("declare RabbitMQ exchange %q: %w", exchange, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, err
	}
	if _, err := channel.QueueDeclare(queue, true, false, false, false, nil); err != nil {
		closeResources()
		return nil, fmt.Errorf("declare RabbitMQ queue %q: %w", queue, err)
	}

	if err := ctx.Err(); err != nil {
		closeResources()
		return nil, err
	}
	if err := channel.QueueBind(queue, routingKey, exchange, false, nil); err != nil {
		closeResources()
		return nil, fmt.Errorf("bind RabbitMQ queue %q: %w", queue, err)
	}

	publishSlots := make(chan struct{}, 1)
	publishSlots <- struct{}{}
	return &rabbitPublisher{
		publishSlots:  publishSlots,
		connection:    connection,
		channel:       channel,
		exchange:      exchange,
		queue:         queue,
		routingKey:    routingKey,
		confirmations: confirmations,
	}, nil
}

func (p *rabbitPublisher) Close() error {
	if p.publishSlots == nil {
		return nil
	}

	p.stateMu.Lock()
	channel := p.channel
	connection := p.connection
	p.channel = nil
	p.connection = nil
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

func (p *rabbitPublisher) Ping(ctx context.Context) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	p.stateMu.Lock()
	connection := p.connection
	p.stateMu.Unlock()
	if connection == nil || connection.IsClosed() {
		return errors.New("RabbitMQ publisher is closed")
	}
	return nil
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

func (p *rabbitPublisher) PublishDocumentProcess(ctx context.Context, event ProcessEvent) error {
	if err := ctx.Err(); err != nil {
		return err
	}

	body, err := json.Marshal(event)
	if err != nil {
		return fmt.Errorf("marshal document process event: %w", err)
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
	p.stateMu.Lock()
	channel := p.channel
	connection := p.connection
	p.stateMu.Unlock()
	if channel == nil || connection == nil {
		p.publishSlots <- struct{}{}
		return errors.New("RabbitMQ publisher is closed")
	}

	deliveryTag := channel.GetNextPublishSeqNo()
	err = channel.PublishWithContext(ctx, p.exchange, p.routingKey, false, false, amqp091.Publishing{
		ContentType:  "application/json",
		DeliveryMode: amqp091.Persistent,
		Body:         body,
	})
	if err != nil {
		p.publishSlots <- struct{}{}
		if ctxErr := ctx.Err(); ctxErr != nil {
			return ctxErr
		}
		return fmt.Errorf("publish document process event: %w", err)
	}

	err = waitForConfirmation(ctx, p.confirmations, deliveryTag)
	if ctxErr := ctx.Err(); ctxErr != nil {
		go func() {
			_ = waitForConfirmation(context.Background(), p.confirmations, deliveryTag)
			p.publishSlots <- struct{}{}
		}()
		return ctxErr
	}
	p.publishSlots <- struct{}{}
	return err
}
