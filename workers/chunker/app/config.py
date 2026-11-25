import os
from dataclasses import dataclass

from rag_worker_shared.config import (
    DEFAULT_RABBITMQ_EXCHANGE,
    DEFAULT_RABBITMQ_URL,
    ChunkingConfig,
    EmbeddingConfig,
    parse_int_env,
    require_env,
)

__all__ = ["ChunkingConfig", "EmbeddingConfig", "Settings"]


@dataclass(frozen=True)
class Settings:
    database_url: str
    rabbitmq_url: str
    rabbitmq_exchange: str
    rabbitmq_queue: str
    rabbitmq_routing_key: str
    chunk_size_chars: int
    chunk_overlap_chars: int
    chunker_max_attempts: int
    chunker_version: str
    embedding: EmbeddingConfig

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = require_env("DATABASE_URL")
        chunking = ChunkingConfig.from_env()
        chunker_max_attempts = parse_int_env(
            "CHUNKER_MAX_ATTEMPTS",
            3,
            min_value=1,
            max_value=100,
            error_message="CHUNKER_MAX_ATTEMPTS must be an integer from 1 to 100",
        )

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv("RABBITMQ_URL", DEFAULT_RABBITMQ_URL),
            rabbitmq_exchange=os.getenv(
                "RABBITMQ_EXCHANGE", DEFAULT_RABBITMQ_EXCHANGE
            ),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-chunking"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.chunk"
            ),
            chunk_size_chars=chunking.size_chars,
            chunk_overlap_chars=chunking.overlap_chars,
            chunker_max_attempts=chunker_max_attempts,
            chunker_version=chunking.version,
            embedding=EmbeddingConfig.from_env(),
        )
