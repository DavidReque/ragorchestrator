import pytest

from app.config import ChunkingConfig, EmbeddingConfig, Settings

ENV_DEFAULTS = (
    "RABBITMQ_URL",
    "RABBITMQ_EXCHANGE",
    "RABBITMQ_QUEUE",
    "RABBITMQ_ROUTING_KEY",
    "CHUNK_SIZE_CHARS",
    "CHUNK_OVERLAP_CHARS",
    "CHUNKER_MAX_ATTEMPTS",
    "CHUNKER_VERSION",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDER_VERSION",
)


def set_minimal_env(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    for name in ENV_DEFAULTS:
        monkeypatch.delenv(name, raising=False)


def test_settings_from_env_uses_chunker_defaults(monkeypatch):
    set_minimal_env(monkeypatch)

    settings = Settings.from_env()

    assert settings.database_url == "postgres://db/rag"
    assert settings.rabbitmq_url == "amqp://rag:rag@rabbitmq:5672/"
    assert settings.rabbitmq_exchange == "rag.events"
    assert settings.rabbitmq_queue == "document-chunking"
    assert settings.rabbitmq_routing_key == "document.chunk"
    assert settings.chunk_size_chars == 4000
    assert settings.chunk_overlap_chars == 400
    assert settings.chunker_max_attempts == 3
    assert settings.chunker_version == "structure-v1"


def test_settings_requires_database_url(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


def test_settings_rejects_non_positive_chunk_size(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("CHUNK_SIZE_CHARS", "0")

    with pytest.raises(ValueError, match="CHUNK_SIZE_CHARS"):
        Settings.from_env()


def test_settings_rejects_negative_chunk_overlap(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("CHUNK_OVERLAP_CHARS", "-1")

    with pytest.raises(ValueError, match="CHUNK_OVERLAP_CHARS"):
        Settings.from_env()


def test_settings_rejects_overlap_equal_to_size(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("CHUNK_SIZE_CHARS", "100")
    monkeypatch.setenv("CHUNK_OVERLAP_CHARS", "100")

    with pytest.raises(ValueError, match="CHUNK_OVERLAP_CHARS"):
        Settings.from_env()


def test_settings_rejects_non_positive_max_attempts(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("CHUNKER_MAX_ATTEMPTS", "0")

    with pytest.raises(ValueError, match="CHUNKER_MAX_ATTEMPTS"):
        Settings.from_env()


def test_settings_rejects_empty_chunker_version(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("CHUNKER_VERSION", "")

    with pytest.raises(ValueError, match="CHUNKER_VERSION"):
        Settings.from_env()


def test_settings_from_env_uses_embedding_defaults(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.delenv("EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("EMBEDDING_DIMENSIONS", raising=False)
    monkeypatch.delenv("EMBEDDER_VERSION", raising=False)

    settings = Settings.from_env()

    assert settings.embedding.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.embedding.dimensions == 384
    assert settings.embedding.version == "sentence-transformers-v1"


def test_settings_rejects_non_positive_embedding_dimensions(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", "0")

    with pytest.raises(ValueError, match="EMBEDDING_DIMENSIONS"):
        Settings.from_env()


def test_settings_rejects_empty_embedding_model(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDING_MODEL", "   ")

    with pytest.raises(ValueError, match="EMBEDDING_MODEL"):
        Settings.from_env()


def test_settings_rejects_empty_embedder_version(monkeypatch):
    set_minimal_env(monkeypatch)
    monkeypatch.setenv("EMBEDDER_VERSION", "")

    with pytest.raises(ValueError, match="EMBEDDER_VERSION"):
        Settings.from_env()


def test_embedding_config_as_payload_uses_stable_keys():
    config = EmbeddingConfig(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        dimensions=384,
        version="sentence-transformers-v1",
    )

    assert config.as_payload() == {
        "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
        "embedding_dimension": 384,
        "embedder_version": "sentence-transformers-v1",
    }


def test_chunking_config_from_payload_round_trip():
    config = ChunkingConfig.from_payload(
        {
            "chunk_size_chars": 4000,
            "chunk_overlap_chars": 400,
            "chunker_version": "chars-v1",
        }
    )

    assert config == ChunkingConfig(
        size_chars=4000, overlap_chars=400, version="chars-v1"
    )


def test_chunking_config_from_payload_rejects_missing_key():
    with pytest.raises(ValueError, match="missing keys"):
        ChunkingConfig.from_payload(
            {"chunk_size_chars": 4000, "chunker_version": "chars-v1"}
        )


@pytest.mark.parametrize("payload", [None, [], "invalid"])
def test_chunking_config_from_payload_rejects_non_object(payload):
    with pytest.raises(ValueError, match="must be an object"):
        ChunkingConfig.from_payload(payload)


def test_chunking_config_from_payload_rejects_extra_key():
    with pytest.raises(ValueError, match="unexpected keys"):
        ChunkingConfig.from_payload(
            {
                "chunk_size_chars": 4000,
                "chunk_overlap_chars": 400,
                "chunker_version": "chars-v1",
                "unexpected": 1,
            }
        )


@pytest.mark.parametrize(
    "payload",
    [
        {
            "chunk_size_chars": "4000",
            "chunk_overlap_chars": 400,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": True,
            "chunk_overlap_chars": 400,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": 4000,
            "chunk_overlap_chars": False,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": 4000,
            "chunk_overlap_chars": 400,
            "chunker_version": 1,
        },
        {
            "chunk_size_chars": 4000.0,
            "chunk_overlap_chars": 400,
            "chunker_version": "chars-v1",
        },
    ],
)
def test_chunking_config_from_payload_rejects_wrong_types(payload):
    with pytest.raises(ValueError):
        ChunkingConfig.from_payload(payload)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "chunk_size_chars": 0,
            "chunk_overlap_chars": 0,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": 100,
            "chunk_overlap_chars": -1,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": 100,
            "chunk_overlap_chars": 100,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": 100,
            "chunk_overlap_chars": 101,
            "chunker_version": "chars-v1",
        },
        {
            "chunk_size_chars": 4000,
            "chunk_overlap_chars": 400,
            "chunker_version": "",
        },
        {
            "chunk_size_chars": 4000,
            "chunk_overlap_chars": 400,
            "chunker_version": "   ",
        },
    ],
)
def test_chunking_config_from_payload_rejects_out_of_range(payload):
    with pytest.raises(ValueError):
        ChunkingConfig.from_payload(payload)
