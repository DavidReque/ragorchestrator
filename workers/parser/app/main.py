import logging
from functools import partial

from .event import ProcessEvent, parse_event
from .repository import ProcessingRepository
from .worker import process_message

try:
    import pika
except ImportError:  # pragma: no cover - installed by the worker package
    pika = None


logger = logging.getLogger(__name__)


def main():
    global pika
    logging.basicConfig(level=logging.INFO)

    from .config import Settings

    settings = Settings.from_env()
    repository = ProcessingRepository(
        settings.database_url,
        max_attempts=settings.parser_max_attempts,
    )

    if pika is None:
        import pika as pika_module

        pika = pika_module

    url = settings.rabbitmq_url
    exchange = settings.rabbitmq_exchange
    queue = settings.rabbitmq_queue
    routing_key = settings.rabbitmq_routing_key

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
        callback = partial(
            process_message,
            repository=repository,
            settings=settings,
        )
        channel.basic_consume(
            queue=queue,
            on_message_callback=callback,
            auto_ack=False,
        )
        channel.start_consuming()
    except KeyboardInterrupt:
        logger.info("parser worker stopped")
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


if __name__ == "__main__":
    main()
