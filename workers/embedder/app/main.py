import logging
from functools import partial

from rag_worker_shared.runner import run_rabbitmq_consumer

from .provider import SentenceTransformerProvider
from .repository import EmbeddingRepository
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
    repository = EmbeddingRepository(
        settings.database_url,
        max_attempts=settings.embedder_max_attempts,
    )
    provider = SentenceTransformerProvider(
        batch_size=settings.embedding_batch_size,
        model_name=settings.embedding.model_name,
    )

    if pika is None:
        import pika as pika_module

        pika = pika_module

    callback = partial(
        process_message,
        repository=repository,
        settings=settings,
        provider=provider,
    )
    run_rabbitmq_consumer(
        pika_module=pika,
        rabbitmq_url=settings.rabbitmq_url,
        exchange=settings.rabbitmq_exchange,
        queue=settings.rabbitmq_queue,
        routing_key=settings.rabbitmq_routing_key,
        callback=callback,
        repository=repository,
        worker_name="embedder",
        logger=logger,
    )


if __name__ == "__main__":
    main()
