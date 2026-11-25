import logging
from typing import Any


def run_rabbitmq_consumer(
    *,
    pika_module: Any,
    rabbitmq_url: str,
    exchange: str,
    queue: str,
    routing_key: str,
    callback: Any,
    repository: Any,
    worker_name: str,
    logger: logging.Logger,
) -> None:
    connection = None
    channel = None
    try:
        connection = pika_module.BlockingConnection(
            pika_module.URLParameters(rabbitmq_url)
        )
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
            on_message_callback=callback,
            auto_ack=False,
        )
        channel.start_consuming()
    except KeyboardInterrupt:
        logger.info("%s worker stopped", worker_name)
    finally:
        try:
            if channel is not None:
                channel.close()
        finally:
            try:
                if connection is not None:
                    connection.close()
            finally:
                repository.close()
