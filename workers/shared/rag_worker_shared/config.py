import os
from dataclasses import dataclass

DEFAULT_EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_EMBEDDING_DIMENSIONS = 384
DEFAULT_EMBEDDER_VERSION = "sentence-transformers-v1"
DEFAULT_CHUNK_SIZE_CHARS = 4000
DEFAULT_CHUNK_OVERLAP_CHARS = 400
DEFAULT_CHUNKER_VERSION = "structure-v1"
DEFAULT_RABBITMQ_URL = "amqp://rag:rag@rabbitmq:5672/"
DEFAULT_RABBITMQ_EXCHANGE = "rag.events"


def require_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"{name} must be set")
    return value


def parse_int_env(
    name: str,
    default: int,
    *,
    min_value: int,
    max_value: int | None = None,
    error_message: str,
) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(error_message) from exc
    if value < min_value or (max_value is not None and value > max_value):
        raise ValueError(error_message)
    return value


def _validate_payload_keys(
    payload: object, expected: set[str], label: str
) -> dict[str, object]:
    if not isinstance(payload, dict):
        raise ValueError(f"{label} payload must be an object")

    keys = set(payload.keys())
    missing = expected - keys
    if missing:
        raise ValueError(f"{label} payload missing keys: {sorted(missing)}")
    extra = keys - expected
    if extra:
        raise ValueError(f"{label} payload has unexpected keys: {sorted(extra)}")
    return payload


@dataclass(frozen=True)
class ChunkingConfig:
    size_chars: int
    overlap_chars: int
    version: str

    @classmethod
    def from_env(cls) -> "ChunkingConfig":
        size_chars = parse_int_env(
            "CHUNK_SIZE_CHARS",
            DEFAULT_CHUNK_SIZE_CHARS,
            min_value=1,
            error_message="CHUNK_SIZE_CHARS must be a positive integer",
        )
        overlap_chars = parse_int_env(
            "CHUNK_OVERLAP_CHARS",
            DEFAULT_CHUNK_OVERLAP_CHARS,
            min_value=0,
            error_message="CHUNK_OVERLAP_CHARS must be an integer >= 0",
        )
        if overlap_chars >= size_chars:
            raise ValueError(
                "CHUNK_OVERLAP_CHARS must be less than CHUNK_SIZE_CHARS"
            )

        version = os.getenv("CHUNKER_VERSION", DEFAULT_CHUNKER_VERSION)
        if not version or not version.strip():
            raise ValueError("CHUNKER_VERSION must be non-empty")

        return cls(
            size_chars=size_chars,
            overlap_chars=overlap_chars,
            version=version,
        )

    @classmethod
    def from_payload(cls, payload: dict[str, object]) -> "ChunkingConfig":
        data = _validate_payload_keys(
            payload,
            {"chunk_size_chars", "chunk_overlap_chars", "chunker_version"},
            "chunking",
        )

        size_chars = data["chunk_size_chars"]
        if (
            isinstance(size_chars, bool)
            or not isinstance(size_chars, int)
            or size_chars <= 0
        ):
            raise ValueError("chunk_size_chars must be a positive integer")

        overlap_chars = data["chunk_overlap_chars"]
        if (
            isinstance(overlap_chars, bool)
            or not isinstance(overlap_chars, int)
            or overlap_chars < 0
        ):
            raise ValueError("chunk_overlap_chars must be an integer >= 0")
        if overlap_chars >= size_chars:
            raise ValueError(
                "chunk_overlap_chars must be less than chunk_size_chars"
            )

        version = data["chunker_version"]
        if not isinstance(version, str) or not version.strip():
            raise ValueError("chunker_version must be non-empty")

        return cls(
            size_chars=size_chars,
            overlap_chars=overlap_chars,
            version=version,
        )

    def as_payload(self) -> dict[str, object]:
        return {
            "chunk_size_chars": self.size_chars,
            "chunk_overlap_chars": self.overlap_chars,
            "chunker_version": self.version,
        }


@dataclass(frozen=True)
class EmbeddingConfig:
    model_name: str
    dimensions: int
    version: str

    @classmethod
    def from_env(cls) -> "EmbeddingConfig":
        model_name = os.getenv("EMBEDDING_MODEL", DEFAULT_EMBEDDING_MODEL).strip()
        if not model_name:
            raise ValueError("EMBEDDING_MODEL must be non-empty")

        dimensions = parse_int_env(
            "EMBEDDING_DIMENSIONS",
            DEFAULT_EMBEDDING_DIMENSIONS,
            min_value=1,
            error_message="EMBEDDING_DIMENSIONS must be positive",
        )

        version = os.getenv("EMBEDDER_VERSION", DEFAULT_EMBEDDER_VERSION).strip()
        if not version:
            raise ValueError("EMBEDDER_VERSION must be non-empty")

        return cls(model_name, dimensions, version)

    @classmethod
    def from_payload(cls, payload: dict) -> "EmbeddingConfig":
        data = _validate_payload_keys(
            payload,
            {"embedding_model", "embedding_dimension", "embedder_version"},
            "embedding",
        )

        model_name = data["embedding_model"]
        if not isinstance(model_name, str) or not model_name.strip():
            raise ValueError("embedding_model must be non-empty")

        dimension = data["embedding_dimension"]
        if isinstance(dimension, bool) or not isinstance(dimension, int):
            raise ValueError("embedding_dimension must be a positive integer")
        if dimension <= 0:
            raise ValueError("embedding_dimension must be positive")

        version = data["embedder_version"]
        if not isinstance(version, str) or not version.strip():
            raise ValueError("embedder_version must be non-empty")

        return cls(model_name.strip(), dimension, version.strip())

    def as_payload(self) -> dict[str, object]:
        return {
            "embedding_model": self.model_name,
            "embedding_dimension": self.dimensions,
            "embedder_version": self.version,
        }
