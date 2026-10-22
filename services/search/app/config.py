import os
from dataclasses import dataclass


DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_DIMENSIONS = 384
DEFAULT_VERSION = "sentence-transformers-v1"


@dataclass(frozen=True)
class EmbeddingConfig:
    model_name: str
    dimensions: int
    version: str


@dataclass(frozen=True)
class Settings:
    database_url: str
    http_addr: str
    embedding: EmbeddingConfig
    sentence_transformers_home: str

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = _text("DATABASE_URL", "")
        http_addr = _text("SEARCH_HTTP_ADDR", ":8090")
        embedding = EmbeddingConfig(
            model_name=_text("EMBEDDING_MODEL", DEFAULT_MODEL),
            dimensions=_dimensions("EMBEDDING_DIMENSIONS"),
            version=_text("EMBEDDER_VERSION", DEFAULT_VERSION),
        )
        return cls(
            database_url=database_url,
            http_addr=http_addr,
            embedding=embedding,
            sentence_transformers_home=_text(
                "SENTENCE_TRANSFORMERS_HOME", "/opt/model-cache"
            ),
        )


def _text(name: str, default: str) -> str:
    value = os.getenv(name, default).strip()
    if not value:
        raise ValueError(f"{name} must be non-empty")
    return value


def _dimensions(name: str) -> int:
    raw = os.getenv(name, str(DEFAULT_DIMENSIONS)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be {DEFAULT_DIMENSIONS}") from exc
    if value != DEFAULT_DIMENSIONS:
        raise ValueError(f"{name} must be {DEFAULT_DIMENSIONS}")
    return value
