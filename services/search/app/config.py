import os
from dataclasses import dataclass
from urllib.parse import urlparse


DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_DIMENSIONS = 384
DEFAULT_VERSION = "sentence-transformers-v1"
DEFAULT_CONTEXT_CHUNKS = 5 # Maximum number of context chunks to use when answering questions
DEFAULT_LLM_TIMEOUT_SECONDS = 50.0
VALID_BACKENDS = ("local", "external")


@dataclass(frozen=True)
class EmbeddingConfig:
    model_name: str
    dimensions: int
    version: str


@dataclass(frozen=True)
class LLMConfig:
    backend: str
    base_url: str
    model: str
    api_key: str | None
    timeout_seconds: float


@dataclass(frozen=True)
class Settings:
    database_url: str
    http_addr: str
    embedding: EmbeddingConfig
    sentence_transformers_home: str
    llm: LLMConfig | None = None
    answer_context_chunks: int = DEFAULT_CONTEXT_CHUNKS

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
            llm=_llm_config(),
            answer_context_chunks=_context_chunks(),
        )


def _text(name: str, default: str) -> str:
    value = os.getenv(name, default).strip()
    if not value:
        raise ValueError(f"{name} must be non-empty")
    return value


def _optional_text(name: str) -> str | None:
    value = os.getenv(name, "").strip()
    return value or None


def _dimensions(name: str) -> int:
    raw = os.getenv(name, str(DEFAULT_DIMENSIONS)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be {DEFAULT_DIMENSIONS}") from exc
    if value != DEFAULT_DIMENSIONS:
        raise ValueError(f"{name} must be {DEFAULT_DIMENSIONS}")
    return value


def _llm_config() -> LLMConfig | None:
    backend = _optional_text("LLM_BACKEND")
    base_url = _optional_text("LLM_BASE_URL")
    model = _optional_text("LLM_MODEL")
    api_key = _optional_text("LLM_API_KEY")

    if backend is None and base_url is None and model is None and api_key is None:
        return None

    if backend is None or base_url is None or model is None:
        raise ValueError("LLM_BACKEND, LLM_BASE_URL, and LLM_MODEL must all be set")

    if backend not in VALID_BACKENDS:
        raise ValueError("LLM_BACKEND must be 'local' or 'external'")

    _validate_llm_base_url(base_url)

    if backend == "external" and api_key is None:
        raise ValueError("LLM_API_KEY must be set for external backend")

    return LLMConfig(
        backend=backend,
        base_url=base_url,
        model=model,
        api_key=api_key,
        timeout_seconds=_llm_timeout_seconds(),
    )


def _validate_llm_base_url(value: str) -> None:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("LLM_BASE_URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("LLM_BASE_URL must not contain credentials")


def _llm_timeout_seconds() -> float:
    raw = os.getenv("LLM_TIMEOUT", str(DEFAULT_LLM_TIMEOUT_SECONDS)).strip()
    if raw.endswith("s"):
        raw = raw[:-1]
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError("LLM_TIMEOUT must be a positive number of seconds") from exc
    if value <= 0:
        raise ValueError("LLM_TIMEOUT must be a positive number of seconds")
    return value


def _context_chunks() -> int:
    raw = os.getenv("ANSWER_CONTEXT_CHUNKS", str(DEFAULT_CONTEXT_CHUNKS)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(
            "ANSWER_CONTEXT_CHUNKS must be an integer between 1 and 10"
        ) from exc
    if not 1 <= value <= 10:
        raise ValueError("ANSWER_CONTEXT_CHUNKS must be an integer between 1 and 10")
    return value
