import math
import os
from dataclasses import dataclass
from urllib.parse import urlparse


DEFAULT_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
DEFAULT_DIMENSIONS = 384
DEFAULT_VERSION = "sentence-transformers-v1"
DEFAULT_CONTEXT_CHUNKS = 5 # Maximum number of context chunks to use when answering questions
DEFAULT_ANSWER_NEIGHBOR_WINDOW = 0
DEFAULT_ANSWER_MAX_CONTEXT_CHARS = 16_000
DEFAULT_LLM_TIMEOUT_SECONDS = 50.0
DEFAULT_DB_POOL_MIN_SIZE = 1
DEFAULT_DB_POOL_MAX_SIZE = 10
DEFAULT_DB_POOL_TIMEOUT_SECONDS = 5.0
DEFAULT_RERANK_MAX_CANDIDATES = 50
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
class PoolConfig:
    min_size: int = DEFAULT_DB_POOL_MIN_SIZE
    max_size: int = DEFAULT_DB_POOL_MAX_SIZE
    timeout_seconds: float = DEFAULT_DB_POOL_TIMEOUT_SECONDS


@dataclass(frozen=True)
class RerankConfig:
    model_name: str
    max_candidates: int = DEFAULT_RERANK_MAX_CANDIDATES


@dataclass(frozen=True)
class AnswerContextConfig:
    neighbor_window: int = DEFAULT_ANSWER_NEIGHBOR_WINDOW
    max_context_chars: int = DEFAULT_ANSWER_MAX_CONTEXT_CHARS


@dataclass(frozen=True)
class Settings:
    database_url: str
    http_addr: str
    embedding: EmbeddingConfig
    sentence_transformers_home: str
    llm: LLMConfig | None = None
    answer_context_chunks: int = DEFAULT_CONTEXT_CHUNKS
    answer_context: AnswerContextConfig = AnswerContextConfig()
    db_pool: PoolConfig = PoolConfig()
    rerank: RerankConfig | None = None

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
            answer_context=_answer_context_config(),
            db_pool=_pool_config(),
            rerank=_rerank_config(),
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
        timeout_seconds=_positive_seconds(
            "LLM_TIMEOUT", DEFAULT_LLM_TIMEOUT_SECONDS
        ),
    )


def _validate_llm_base_url(value: str) -> None:
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("LLM_BASE_URL must be an absolute HTTP(S) URL")
    if parsed.username or parsed.password:
        raise ValueError("LLM_BASE_URL must not contain credentials")


def _positive_seconds(name: str, default: float) -> float:
    raw = os.getenv(name, str(default)).strip()
    if raw.endswith("s"):
        raw = raw[:-1]
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a positive number of seconds") from exc
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f"{name} must be a positive number of seconds")
    return value


def _bounded_int(
    name: str, default: int, min_value: int, max_value: int, error_message: str
) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(error_message) from exc
    if not min_value <= value <= max_value:
        raise ValueError(error_message)
    return value

# Get the number of context chunks for answer generation
def _context_chunks() -> int:
    return _bounded_int(
        "ANSWER_CONTEXT_CHUNKS",
        DEFAULT_CONTEXT_CHUNKS,
        1,
        10,
        "ANSWER_CONTEXT_CHUNKS must be an integer between 1 and 10",
    )


def _answer_context_config() -> AnswerContextConfig:
    return AnswerContextConfig(
        neighbor_window=_bounded_int(
            "ANSWER_NEIGHBOR_WINDOW",
            DEFAULT_ANSWER_NEIGHBOR_WINDOW,
            0,
            2,
            "ANSWER_NEIGHBOR_WINDOW must be an integer between 0 and 2",
        ),
        max_context_chars=_bounded_int(
            "ANSWER_MAX_CONTEXT_CHARS",
            DEFAULT_ANSWER_MAX_CONTEXT_CHARS,
            1_000,
            100_000,
            "ANSWER_MAX_CONTEXT_CHARS must be an integer between 1000 and 100000",
        ),
    )

# Get the database connection pool configuration
def _pool_config() -> PoolConfig:
    min_size = _bounded_int(
        "DB_POOL_MIN_SIZE",
        DEFAULT_DB_POOL_MIN_SIZE,
        1,
        100,
        "DB_POOL_MIN_SIZE must be an integer between 1 and 100",
    )
    max_size = _bounded_int(
        "DB_POOL_MAX_SIZE",
        DEFAULT_DB_POOL_MAX_SIZE,
        min_size,
        100,
        "DB_POOL_MAX_SIZE must be an integer between DB_POOL_MIN_SIZE and 100",
    )
    timeout_seconds = _positive_seconds(
        "DB_POOL_TIMEOUT", DEFAULT_DB_POOL_TIMEOUT_SECONDS
    )
    return PoolConfig(
        min_size=min_size,
        max_size=max_size,
        timeout_seconds=timeout_seconds,
    )


def _rerank_config() -> RerankConfig | None:
    # Validate candidate bounds even when reranking is disabled so invalid env config fails fast.
    max_candidates = _bounded_int(
        "RERANK_MAX_CANDIDATES",
        DEFAULT_RERANK_MAX_CANDIDATES,
        1,
        100,
        "RERANK_MAX_CANDIDATES must be an integer between 1 and 100",
    )
    model_name = _optional_text("RERANK_MODEL")
    if model_name is None:
        return None
    return RerankConfig(
        model_name=model_name,
        max_candidates=max_candidates,
    )
