import os
from dataclasses import dataclass

from rag_worker_shared.config import (
    DEFAULT_RABBITMQ_EXCHANGE,
    DEFAULT_RABBITMQ_URL,
    EmbeddingConfig,
    parse_int_env,
    require_env,
)

__all__ = ["EmbeddingConfig", "Settings"]


@dataclass(frozen=True)
class Settings:
    database_url: str
    rabbitmq_url: str
    rabbitmq_exchange: str
    rabbitmq_queue: str
    rabbitmq_routing_key: str
    embedding: EmbeddingConfig
    embedding_batch_size: int
    embedder_max_attempts: int

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = require_env("DATABASE_URL")

        embedding_batch_size = parse_int_env(
            "EMBEDDING_BATCH_SIZE",
            32,
            min_value=1,
            error_message="EMBEDDING_BATCH_SIZE must be a positive integer",
        )

        embedder_max_attempts = parse_int_env(
            "EMBEDDER_MAX_ATTEMPTS",
            3,
            min_value=1,
            max_value=100,
            error_message="EMBEDDER_MAX_ATTEMPTS must be an integer from 1 to 100",
        )

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv("RABBITMQ_URL", DEFAULT_RABBITMQ_URL),
            rabbitmq_exchange=os.getenv(
                "RABBITMQ_EXCHANGE", DEFAULT_RABBITMQ_EXCHANGE
            ),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-embedding"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.embed"
            ),
            embedding=EmbeddingConfig.from_env(),
            embedding_batch_size=embedding_batch_size,
            embedder_max_attempts=embedder_max_attempts,
        )
