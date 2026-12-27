import logging
from functools import partial

from rag_worker_shared.runner import run_rabbitmq_consumer

from .event import ProcessEvent, parse_event
from .parsers.ocr import build_ocr_provider
from .parsers.router import build_router
from .repository import ProcessingRepository
from .worker import process_message

__all__ = ["ProcessEvent", "main", "parse_event"]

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
    ocr_provider = build_ocr_provider(settings.ocr, validate=True)
    router = build_router(ocr_provider=ocr_provider)
    repository = ProcessingRepository(
        settings.database_url,
        max_attempts=settings.parser_max_attempts,
    )

    if pika is None:
        import pika as pika_module

        pika = pika_module

    callback = partial(
        process_message,
        repository=repository,
        settings=settings,
        extractor=router.parse,
    )
    run_rabbitmq_consumer(
        pika_module=pika,
        rabbitmq_url=settings.rabbitmq_url,
        exchange=settings.rabbitmq_exchange,
        queue=settings.rabbitmq_queue,
        routing_key=settings.rabbitmq_routing_key,
        callback=callback,
        repository=repository,
        worker_name="parser",
        logger=logger,
        heartbeat_keepalive=settings.ocr.enabled,
    )


if __name__ == "__main__":
    main()
