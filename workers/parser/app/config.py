import os
from dataclasses import dataclass
from pathlib import Path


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

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("DATABASE_URL must be set")

        upload_dir_value = os.getenv("UPLOAD_DIR", "").strip()
        if not upload_dir_value:
            raise ValueError("UPLOAD_DIR must be set")
        upload_dir = Path(upload_dir_value).resolve(strict=False)
        if not upload_dir.is_dir():
            raise ValueError("UPLOAD_DIR must be an existing directory")

        attempts_value = os.getenv("PARSER_MAX_ATTEMPTS", "3")
        try:
            parser_max_attempts = int(attempts_value)
        except (TypeError, ValueError) as exc:
            raise ValueError("PARSER_MAX_ATTEMPTS must be an integer from 1 to 100") from exc
        if not 1 <= parser_max_attempts <= 100:
            raise ValueError("PARSER_MAX_ATTEMPTS must be an integer from 1 to 100")

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv(
                "RABBITMQ_URL", "amqp://rag:rag@rabbitmq:5672/"
            ),
            rabbitmq_exchange=os.getenv("RABBITMQ_EXCHANGE", "rag.events"),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-processing"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.process"
            ),
            upload_dir=upload_dir,
            parser_max_attempts=parser_max_attempts,
            parser_version=os.getenv("PARSER_VERSION", "pymupdf-v1"),
        )
