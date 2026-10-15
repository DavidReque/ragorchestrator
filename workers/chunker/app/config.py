import os
from dataclasses import dataclass


@dataclass(frozen=True)
class ChunkingConfig:
    size_chars: int
    overlap_chars: int
    version: str

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> "ChunkingConfig":
        if not isinstance(payload, dict):
            raise ValueError("chunking payload must be an object")

        expected = {"chunk_size_chars", "chunk_overlap_chars", "chunker_version"}
        keys = set(payload.keys())
        missing = expected - keys
        if missing:
            raise ValueError(
                f"chunking payload missing keys: {sorted(missing)}"
            )
        extra = keys - expected
        if extra:
            raise ValueError(
                f"chunking payload has unexpected keys: {sorted(extra)}"
            )

        size_chars = payload["chunk_size_chars"]
        if isinstance(size_chars, bool) or not isinstance(size_chars, int):
            raise ValueError("chunk_size_chars must be a positive integer")
        if size_chars <= 0:
            raise ValueError("chunk_size_chars must be a positive integer")

        overlap_chars = payload["chunk_overlap_chars"]
        if isinstance(overlap_chars, bool) or not isinstance(overlap_chars, int):
            raise ValueError("chunk_overlap_chars must be an integer >= 0")
        if overlap_chars < 0:
            raise ValueError("chunk_overlap_chars must be an integer >= 0")
        if overlap_chars >= size_chars:
            raise ValueError(
                "chunk_overlap_chars must be less than chunk_size_chars"
            )

        version = payload["chunker_version"]
        if not isinstance(version, str):
            raise ValueError("chunker_version must be non-empty")
        if not version.strip():
            raise ValueError("chunker_version must be non-empty")

        return cls(
            size_chars=size_chars,
            overlap_chars=overlap_chars,
            version=version,
        )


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
        version = os.getenv("EMBEDDER_VERSION", "sentence-transformers-v1").strip()
        if not model_name:
            raise ValueError("EMBEDDING_MODEL must be non-empty")
        if dimensions <= 0:
            raise ValueError("EMBEDDING_DIMENSIONS must be positive")
        if not version:
            raise ValueError("EMBEDDER_VERSION must be non-empty")
        return cls(model_name, dimensions, version)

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
    chunk_size_chars: int
    chunk_overlap_chars: int
    chunker_max_attempts: int
    chunker_version: str
    embedding: EmbeddingConfig

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("DATABASE_URL must be set")

        size_value = os.getenv("CHUNK_SIZE_CHARS", "4000")
        try:
            chunk_size_chars = int(size_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "CHUNK_SIZE_CHARS must be a positive integer"
            ) from exc
        if chunk_size_chars <= 0:
            raise ValueError("CHUNK_SIZE_CHARS must be a positive integer")

        overlap_value = os.getenv("CHUNK_OVERLAP_CHARS", "400")
        try:
            chunk_overlap_chars = int(overlap_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "CHUNK_OVERLAP_CHARS must be an integer >= 0"
            ) from exc
        if chunk_overlap_chars < 0:
            raise ValueError("CHUNK_OVERLAP_CHARS must be an integer >= 0")
        if chunk_overlap_chars >= chunk_size_chars:
            raise ValueError(
                "CHUNK_OVERLAP_CHARS must be less than CHUNK_SIZE_CHARS"
            )

        attempts_value = os.getenv("CHUNKER_MAX_ATTEMPTS", "3")
        try:
            chunker_max_attempts = int(attempts_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "CHUNKER_MAX_ATTEMPTS must be an integer from 1 to 100"
            ) from exc
        if not 1 <= chunker_max_attempts <= 100:
            raise ValueError(
                "CHUNKER_MAX_ATTEMPTS must be an integer from 1 to 100"
            )

        chunker_version = os.getenv("CHUNKER_VERSION", "chars-v1")
        if not chunker_version or not chunker_version.strip():
            raise ValueError("CHUNKER_VERSION must be non-empty")

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv(
                "RABBITMQ_URL", "amqp://rag:rag@rabbitmq:5672/"
            ),
            rabbitmq_exchange=os.getenv("RABBITMQ_EXCHANGE", "rag.events"),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-chunking"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.chunk"
            ),
            chunk_size_chars=chunk_size_chars,
            chunk_overlap_chars=chunk_overlap_chars,
            chunker_max_attempts=chunker_max_attempts,
            chunker_version=chunker_version,
            embedding=EmbeddingConfig.from_env(),
        )
