import os
from dataclasses import dataclass


@dataclass(frozen=True)
class EmbeddingConfig:
    model_name: str
    dimensions: int
    version: str

    @classmethod
    def from_env(cls) -> "EmbeddingConfig":
        model_name = os.getenv(
            "EMBEDDING_MODEL",
            "sentence-transformers/all-MiniLM-L6-v2",
        ).strip()
        dimensions = int(os.getenv("EMBEDDING_DIMENSIONS", "384"))
        version = os.getenv(
            "EMBEDDER_VERSION", "sentence-transformers-v1"
        ).strip()
        if not model_name:
            raise ValueError("EMBEDDING_MODEL must be non-empty")
        if dimensions <= 0:
            raise ValueError("EMBEDDING_DIMENSIONS must be positive")
        if not version:
            raise ValueError("EMBEDDER_VERSION must be non-empty")
        return cls(model_name, dimensions, version)

    @classmethod
    def from_payload(cls, payload: dict) -> "EmbeddingConfig":
        if not isinstance(payload, dict):
            raise ValueError("embedding payload must be an object")

        expected = {
            "embedding_model",
            "embedding_dimension",
            "embedder_version",
        }
        keys = set(payload.keys())
        missing = expected - keys
        if missing:
            raise ValueError(
                f"embedding payload missing keys: {sorted(missing)}"
            )
        extra = keys - expected
        if extra:
            raise ValueError(
                f"embedding payload has unexpected keys: {sorted(extra)}"
            )

        model_name = payload["embedding_model"]
        if not isinstance(model_name, str) or not model_name.strip():
            raise ValueError("embedding_model must be non-empty")

        dimension = payload["embedding_dimension"]
        if isinstance(dimension, bool) or not isinstance(dimension, int):
            raise ValueError("embedding_dimension must be a positive integer")
        if dimension <= 0:
            raise ValueError("embedding_dimension must be positive")

        version = payload["embedder_version"]
        if not isinstance(version, str) or not version.strip():
            raise ValueError("embedder_version must be non-empty")

        return cls(model_name.strip(), dimension, version.strip())

    def as_payload(self) -> dict[str, object]:
        return {
            "embedding_model": self.model_name,
            "embedding_dimension": self.dimensions,
            "embedder_version": self.version,
        }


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
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("DATABASE_URL must be set")

        batch_value = os.getenv("EMBEDDING_BATCH_SIZE", "32")
        try:
            embedding_batch_size = int(batch_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "EMBEDDING_BATCH_SIZE must be a positive integer"
            ) from exc
        if embedding_batch_size <= 0:
            raise ValueError("EMBEDDING_BATCH_SIZE must be a positive integer")

        attempts_value = os.getenv("EMBEDDER_MAX_ATTEMPTS", "3")
        try:
            embedder_max_attempts = int(attempts_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "EMBEDDER_MAX_ATTEMPTS must be an integer from 1 to 100"
            ) from exc
        if not 1 <= embedder_max_attempts <= 100:
            raise ValueError(
                "EMBEDDER_MAX_ATTEMPTS must be an integer from 1 to 100"
            )

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv(
                "RABBITMQ_URL", "amqp://rag:rag@rabbitmq:5672/"
            ),
            rabbitmq_exchange=os.getenv("RABBITMQ_EXCHANGE", "rag.events"),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-embedding"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.embed"
            ),
            embedding=EmbeddingConfig.from_env(),
            embedding_batch_size=embedding_batch_size,
            embedder_max_attempts=embedder_max_attempts,
        )
