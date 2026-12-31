import pytest

from app.config import AnswerContextConfig, Settings


SETTING_NAMES = (
    "DATABASE_URL",
    "SEARCH_HTTP_ADDR",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDER_VERSION",
    "SENTENCE_TRANSFORMERS_HOME",
    "LLM_BACKEND",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_API_KEY",
    "LLM_TIMEOUT",
    "ANSWER_CONTEXT_CHUNKS",
    "ANSWER_NEIGHBOR_WINDOW",
    "ANSWER_MAX_CONTEXT_CHARS",
    "DB_POOL_MIN_SIZE", # Minimum number of connections in the database connection pool
    "DB_POOL_MAX_SIZE",
    "DB_POOL_TIMEOUT", # Maximum time to wait for a connection from the database connection pool
    "RERANK_MODEL",
    "RERANK_MAX_CANDIDATES",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_settings_use_phase_4_defaults(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")

    settings = Settings.from_env()

    assert settings.database_url == "postgres://db/rag"
    assert settings.http_addr == ":8090"
    assert settings.embedding.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.embedding.dimensions == 384
    assert settings.embedding.version == "sentence-transformers-v1"
    assert settings.sentence_transformers_home == "/opt/model-cache"


def test_database_url_is_required():
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["", "   "])
def test_database_url_must_not_be_blank(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", value)

    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["383", "385", "0", "not-a-number"])
def test_embedding_dimensions_must_be_384(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", value)

    with pytest.raises(ValueError, match="EMBEDDING_DIMENSIONS"):
        Settings.from_env()


@pytest.mark.parametrize("name", ["EMBEDDING_MODEL", "EMBEDDER_VERSION"])
@pytest.mark.parametrize("value", ["", "   "])
def test_model_and_version_must_not_be_blank(monkeypatch, name, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=name):
        Settings.from_env()


@pytest.mark.parametrize("value", ["", "   "])
def test_http_addr_must_not_be_blank(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("SEARCH_HTTP_ADDR", value)

    with pytest.raises(ValueError, match="SEARCH_HTTP_ADDR"):
        Settings.from_env()


def test_llm_defaults_to_none(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")

    settings = Settings.from_env()

    assert settings.llm is None
    assert settings.answer_context_chunks == 5


def test_local_llm_works_without_api_key(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "local")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "llama3")

    settings = Settings.from_env()

    assert settings.llm is not None
    assert settings.llm.backend == "local"
    assert settings.llm.base_url == "http://localhost:11434/v1"
    assert settings.llm.model == "llama3"
    assert settings.llm.api_key is None
    assert settings.llm.timeout_seconds == 50.0


def test_external_llm_requires_api_key(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "external")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_MODEL", "gpt-test")

    with pytest.raises(ValueError, match="LLM_API_KEY"):
        Settings.from_env()


def test_external_llm_accepts_api_key(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "external")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_MODEL", "gpt-test")
    monkeypatch.setenv("LLM_API_KEY", "sk-test")

    settings = Settings.from_env()

    assert settings.llm is not None
    assert settings.llm.backend == "external"
    assert settings.llm.api_key == "sk-test"


@pytest.mark.parametrize(
    "llm_vars",
    [
        {"LLM_BACKEND": "local"},
        {"LLM_BASE_URL": "http://localhost:11434/v1"},
        {"LLM_MODEL": "llama3"},
        {"LLM_API_KEY": "sk-test"},
        {"LLM_BACKEND": "local", "LLM_BASE_URL": "http://localhost:11434/v1"},
        {"LLM_BACKEND": "local", "LLM_MODEL": "llama3"},
        {"LLM_BASE_URL": "http://localhost:11434/v1", "LLM_MODEL": "llama3"},
    ],
)
def test_partial_llm_configuration_is_rejected(monkeypatch, llm_vars):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    for name, value in llm_vars.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ValueError):
        Settings.from_env()


def test_invalid_backend_is_rejected(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "cloud")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    monkeypatch.setenv("LLM_MODEL", "gpt-test")

    with pytest.raises(ValueError, match="LLM_BACKEND"):
        Settings.from_env()


@pytest.mark.parametrize(
    "url",
    ["not-a-url", "ftp://example.com", "/relative", "http://user:pass@example.com/v1"],
)
def test_invalid_or_credential_bearing_url_is_rejected(monkeypatch, url):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "local")
    monkeypatch.setenv("LLM_BASE_URL", url)
    monkeypatch.setenv("LLM_MODEL", "llama3")

    with pytest.raises(ValueError, match="LLM_BASE_URL"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["0", "-1", "nan", "inf", "-inf", "not-a-number"])
def test_invalid_llm_timeout_is_rejected(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "local")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "llama3")
    monkeypatch.setenv("LLM_TIMEOUT", value)

    with pytest.raises(ValueError, match="LLM_TIMEOUT"):
        Settings.from_env()


def test_llm_timeout_accepts_positive_and_duration_suffix(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("LLM_BACKEND", "local")
    monkeypatch.setenv("LLM_BASE_URL", "http://localhost:11434/v1")
    monkeypatch.setenv("LLM_MODEL", "llama3")
    monkeypatch.setenv("LLM_TIMEOUT", "30s")

    settings = Settings.from_env()

    assert settings.llm.timeout_seconds == 30.0


@pytest.mark.parametrize("value", ["0", "11", "-1", "not-a-number"])
def test_context_chunks_out_of_range_is_rejected(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("ANSWER_CONTEXT_CHUNKS", value)

    with pytest.raises(ValueError, match="ANSWER_CONTEXT_CHUNKS"):
        Settings.from_env()


def test_context_chunks_accepts_valid_value(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("ANSWER_CONTEXT_CHUNKS", "10")

    settings = Settings.from_env()

    assert settings.answer_context_chunks == 10


def test_db_pool_uses_defaults(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")

    settings = Settings.from_env()

    assert settings.db_pool.min_size == 1
    assert settings.db_pool.max_size == 10
    assert settings.db_pool.timeout_seconds == 5.0


def test_db_pool_accepts_custom_values_and_timeout_suffix(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("DB_POOL_MIN_SIZE", "2")
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "25")
    monkeypatch.setenv("DB_POOL_TIMEOUT", "7.5s")

    settings = Settings.from_env()

    assert settings.db_pool.min_size == 2
    assert settings.db_pool.max_size == 25
    assert settings.db_pool.timeout_seconds == 7.5


@pytest.mark.parametrize("value", ["0", "-1", "101", "abc"])
def test_invalid_db_pool_min_size_is_rejected(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("DB_POOL_MIN_SIZE", value)

    with pytest.raises(ValueError, match="DB_POOL_MIN_SIZE"):
        Settings.from_env()


@pytest.mark.parametrize(
    ("min_size", "max_size"),
    [("1", "0"), ("5", "4"), ("20", None), ("1", "101"), ("1", "abc")],
)
def test_invalid_db_pool_max_size_is_rejected(monkeypatch, min_size, max_size):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("DB_POOL_MIN_SIZE", min_size)
    if max_size is not None:
        monkeypatch.setenv("DB_POOL_MAX_SIZE", max_size)

    with pytest.raises(ValueError, match="DB_POOL_MAX_SIZE"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["0", "-2", "nan", "inf", "-inf", "abc"])
def test_invalid_db_pool_timeout_is_rejected(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("DB_POOL_TIMEOUT", value)

    with pytest.raises(ValueError, match="DB_POOL_TIMEOUT"):
        Settings.from_env()


@pytest.mark.parametrize("value", [None, "", "   "])
def test_rerank_defaults_to_none_when_unset_or_blank(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    if value is not None:
        monkeypatch.setenv("RERANK_MODEL", value)

    settings = Settings.from_env()

    assert settings.rerank is None


def test_rerank_uses_default_max_candidates_when_model_is_set(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")

    settings = Settings.from_env()

    assert settings.rerank is not None
    assert settings.rerank.model_name == "cross-encoder/ms-marco-MiniLM-L-6-v2"
    assert settings.rerank.max_candidates == 50


def test_rerank_accepts_custom_max_candidates(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")
    monkeypatch.setenv("RERANK_MAX_CANDIDATES", "30")

    settings = Settings.from_env()

    assert settings.rerank is not None
    assert settings.rerank.max_candidates == 30


@pytest.mark.parametrize("value", ["0", "101", "abc"])
def test_invalid_rerank_max_candidates_is_rejected_even_without_model(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("RERANK_MAX_CANDIDATES", value)

    with pytest.raises(ValueError, match="RERANK_MAX_CANDIDATES"):
        Settings.from_env()


def test_answer_context_uses_conservative_defaults(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")

    settings = Settings.from_env()

    assert settings.answer_context == AnswerContextConfig(
        neighbor_window=0, max_context_chars=16_000
    )


@pytest.mark.parametrize(
    ("neighbor_window", "max_context_chars"),
    [("0", "1000"), ("1", "16000"), ("2", "100000")],
)
def test_answer_context_accepts_valid_bounds(
    monkeypatch, neighbor_window, max_context_chars
):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("ANSWER_NEIGHBOR_WINDOW", neighbor_window)
    monkeypatch.setenv("ANSWER_MAX_CONTEXT_CHARS", max_context_chars)

    settings = Settings.from_env()

    assert settings.answer_context == AnswerContextConfig(
        neighbor_window=int(neighbor_window),
        max_context_chars=int(max_context_chars),
    )


@pytest.mark.parametrize("value", ["-1", "3", "abc", ""])
def test_invalid_answer_neighbor_window_is_rejected_even_without_llm(
    monkeypatch, value
):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("ANSWER_NEIGHBOR_WINDOW", value)

    with pytest.raises(ValueError, match="ANSWER_NEIGHBOR_WINDOW"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["0", "999", "100001", "-5", "abc", ""])
def test_invalid_answer_max_context_chars_is_rejected_even_without_llm(
    monkeypatch, value
):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("ANSWER_MAX_CONTEXT_CHARS", value)

    with pytest.raises(ValueError, match="ANSWER_MAX_CONTEXT_CHARS"):
        Settings.from_env()
