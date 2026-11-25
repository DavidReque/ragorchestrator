import os
from dataclasses import dataclass
from pathlib import Path

from rag_worker_shared.config import (
    DEFAULT_RABBITMQ_EXCHANGE,
    DEFAULT_RABBITMQ_URL,
    ChunkingConfig,
    parse_int_env,
    require_env,
)

__all__ = ["ChunkingConfig", "Settings"]


@dataclass(frozen=True)
class Settings:
    database_url: str
    rabbitmq_url: str
    rabbitmq_exchange: str
    rabbitmq_queue: str
    rabbitmq_routing_key: str
    upload_dir: Path
    parser_max_attempts: int
    parser_version: str
    chunking: ChunkingConfig

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = require_env("DATABASE_URL")

        upload_dir_value = require_env("UPLOAD_DIR")
        upload_dir = Path(upload_dir_value).resolve(strict=False)
        if not upload_dir.is_dir():
            raise ValueError("UPLOAD_DIR must be an existing directory")

        parser_max_attempts = parse_int_env(
            "PARSER_MAX_ATTEMPTS",
            3,
            min_value=1,
            max_value=100,
            error_message="PARSER_MAX_ATTEMPTS must be an integer from 1 to 100",
        )

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv("RABBITMQ_URL", DEFAULT_RABBITMQ_URL),
            rabbitmq_exchange=os.getenv(
                "RABBITMQ_EXCHANGE", DEFAULT_RABBITMQ_EXCHANGE
            ),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-processing"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.process"
            ),
            upload_dir=upload_dir,
            parser_max_attempts=parser_max_attempts,
            parser_version=os.getenv("PARSER_VERSION", "pymupdf-v1"),
            chunking=ChunkingConfig.from_env(),
        )
