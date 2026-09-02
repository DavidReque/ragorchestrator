import logging
import os
from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError

try:
    import pika
except ImportError:  # pragma: no cover - installed by the worker package
    pika = None


logger = logging.getLogger(__name__)


class ProcessEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID
    storage_path: str


def parse_event(body: bytes) -> ProcessEvent:
    try:
        event = ProcessEvent.model_validate_json(body)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid process event: {exc}") from exc

    if event.event_type != "document.process":
        raise ValueError(f"unexpected event type {event.event_type}")
    if event.version != 1:
        raise ValueError(f"unsupported event version {event.version}")

    return event


def process_message(channel, method, properties, body):
    try:
        event = parse_event(body)
    except ValueError as exc:
        logger.warning("rejecting process event: %s", exc)
        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
        return

    logger.info(
        "accepted process event task_id=%s document_id=%s tenant_id=%s",
        event.task_id,
        event.document_id,
        event.tenant_id,
    )
    channel.basic_ack(delivery_tag=method.delivery_tag)


def main():
    global pika
    logging.basicConfig(level=logging.INFO) # Set up basic logging configuration
    if pika is None:
        import pika as pika_module

        pika = pika_module

    url = os.getenv("RABBITMQ_URL", "amqp://rag:rag@rabbitmq:5672/")
    exchange = os.getenv("RABBITMQ_EXCHANGE", "rag.events")
    queue = os.getenv("RABBITMQ_QUEUE", "document-processing")
    routing_key = os.getenv("RABBITMQ_ROUTING_KEY", "document.process")

    connection = None
    channel = None
    try:
        connection = pika.BlockingConnection(pika.URLParameters(url))
        channel = connection.channel()
        channel.exchange_declare(
            exchange=exchange,
            exchange_type="direct",
            durable=True,
        )
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_bind(
            queue=queue,
            exchange=exchange,
            routing_key=routing_key,
        )
        channel.basic_qos(prefetch_count=1)
        channel.basic_consume(
            queue=queue,
            on_message_callback=process_message,
            auto_ack=False,
        )
        channel.start_consuming()
    except KeyboardInterrupt:
        logger.info("parser worker stopped")
    finally:
        if channel is not None:
            try:
                channel.close()
            finally:
                if connection is not None:
                    connection.close()
        elif connection is not None:
            connection.close()


if __name__ == "__main__":
    main()
