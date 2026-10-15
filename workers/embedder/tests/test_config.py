import pytest

from app.config import EmbeddingConfig, Settings

ENV_DEFAULTS = (
    "RABBITMQ_URL",
    "RABBITMQ_EXCHANGE",
    "RABBITMQ_QUEUE",
    "RABBITMQ_ROUTING_KEY",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDING_BATCH_SIZE",
    "EMBEDDER_MAX_ATTEMPTS",
    "EMBEDDER_VERSION",
)


def set_minimal_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    for name in ENV_DEFAULTS:
        monkeypatch.delenv(name, raising=False)


def test_settings_from_env_uses_defaults(monkeypatch):
    set_minimal_env(monkeypatch)

    settings = Settings.from_env()

    assert settings.database_url == "postgres://db/rag"
    assert settings.rabbitmq_url == "amqp://rag:rag@rabbitmq:5672/"
    assert settings.rabbitmq_exchange == "rag.events"
    assert settings.rabbitmq_queue == "document-embedding"
    assert settings.rabbitmq_routing_key == "document.embed"
    assert settings.embedding.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.embedding.dimensions == 384
    assert settings.embedding.version == "sentence-transformers-v1"
    assert settings.embedding_batch_size == 32
    assert settings.embedder_max_attempts == 3


def test_settings_requires_database_url(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


def test_settings_rejects_zero_dimensions(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "0")

    with pytest.raises(ValueError, match="EMBEDDING_DIMENSIONS"):
        Settings.from_env()


def test_settings_rejects_empty_model(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDING_MODEL", "   ")

    with pytest.raises(ValueError, match="EMBEDDING_MODEL"):
        Settings.from_env()


def test_settings_rejects_empty_version(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDER_VERSION", "")

    with pytest.raises(ValueError, match="EMBEDDER_VERSION"):
        Settings.from_env()


def test_settings_rejects_non_positive_batch_size(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDING_BATCH_SIZE", "0")

    with pytest.raises(ValueError, match="EMBEDDING_BATCH_SIZE"):
        Settings.from_env()


def test_settings_rejects_attempts_outside_range(monkeypatch):
    for value in ("0", "101"):
        set_minimal_env(monkeypatch)
        monkeypatch.setenv("EMBEDDER_MAX_ATTEMPTS", value)

        with pytest.raises(ValueError, match="EMBEDDER_MAX_ATTEMPTS"):
            Settings.from_env()


class TestEmbeddingConfigFromPayload:
    def test_valid_payload(self):
        config = EmbeddingConfig.from_payload(
            {
                "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                "embedding_dimension": 384,
                "embedder_version": "sentence-transformers-v1",
            }
        )

        assert config.model_name == "sentence-transformers/all-MiniLM-L6-v2"
        assert config.dimensions == 384
        assert config.version == "sentence-transformers-v1"

    def test_missing_key(self):
        with pytest.raises(ValueError, match="missing keys"):
            EmbeddingConfig.from_payload(
                {
                    "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                    "embedder_version": "sentence-transformers-v1",
                }
            )

    def test_extra_key(self):
        with pytest.raises(ValueError, match="unexpected keys"):
            EmbeddingConfig.from_payload(
                {
                    "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                    "embedding_dimension": 384,
                    "embedder_version": "sentence-transformers-v1",
                    "unexpected": 1,
                }
            )

    @pytest.mark.parametrize(
        "payload",
        [
            {
                "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                "embedding_dimension": "384",
                "embedder_version": "sentence-transformers-v1",
            },
            {
                "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                "embedding_dimension": 384.0,
                "embedder_version": "sentence-transformers-v1",
            },
            {
                "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                "embedding_dimension": 384,
                "embedder_version": "",
            },
        ],
    )
    def test_wrong_type_or_empty(self, payload):
        with pytest.raises(ValueError):
            EmbeddingConfig.from_payload(payload)

    def test_zero_dimension(self):
        with pytest.raises(ValueError, match="dimension"):
            EmbeddingConfig.from_payload(
                {
                    "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                    "embedding_dimension": 0,
                    "embedder_version": "sentence-transformers-v1",
                }
            )
