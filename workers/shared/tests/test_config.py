import pytest

from rag_worker_shared.config import (
    ChunkingConfig,
    EmbeddingConfig,
    parse_int_env,
    require_env,
)


def test_require_env_trims_and_rejects_blank(monkeypatch):
    monkeypatch.delenv("REQ_VAR", raising=False)
    with pytest.raises(ValueError, match="REQ_VAR"):
        require_env("REQ_VAR")

    monkeypatch.setenv("REQ_VAR", "   ")
    with pytest.raises(ValueError, match="REQ_VAR"):
        require_env("REQ_VAR")

    monkeypatch.setenv("REQ_VAR", "  postgres://db/rag  ")
    assert require_env("REQ_VAR") == "postgres://db/rag"


def test_parse_int_env_validates_type_and_bounds(monkeypatch):
    monkeypatch.delenv("INT_VAR", raising=False)
    assert (
        parse_int_env(
            "INT_VAR", 3, min_value=1, max_value=100, error_message="bad INT_VAR"
        )
        == 3
    )

    monkeypatch.setenv("INT_VAR", "42")
    assert (
        parse_int_env(
            "INT_VAR", 3, min_value=1, max_value=100, error_message="bad INT_VAR"
        )
        == 42
    )

    for raw in ("abc", "0", "101"):
        monkeypatch.setenv("INT_VAR", raw)
        with pytest.raises(ValueError, match="bad INT_VAR"):
            parse_int_env(
                "INT_VAR",
                3,
                min_value=1,
                max_value=100,
                error_message="bad INT_VAR",
            )


def test_chunking_config_from_env_and_payload(monkeypatch):
    for name in ("CHUNK_SIZE_CHARS", "CHUNK_OVERLAP_CHARS", "CHUNKER_VERSION"):
        monkeypatch.delenv(name, raising=False)

    cfg = ChunkingConfig.from_env()
    assert cfg == ChunkingConfig(
        size_chars=4000, overlap_chars=400, version="structure-v1"
    )
    assert ChunkingConfig.from_payload(cfg.as_payload()) == cfg

    monkeypatch.setenv("CHUNK_SIZE_CHARS", "100")
    monkeypatch.setenv("CHUNK_OVERLAP_CHARS", "100")
    with pytest.raises(ValueError, match="CHUNK_OVERLAP_CHARS"):
        ChunkingConfig.from_env()


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ("not-a-dict", "must be an object"),
        ({"chunk_size_chars": 100}, "missing keys"),
        (
            {
                "chunk_size_chars": 100,
                "chunk_overlap_chars": 10,
                "chunker_version": "v1",
                "extra": 1,
            },
            "unexpected keys",
        ),
        (
            {
                "chunk_size_chars": True,
                "chunk_overlap_chars": 10,
                "chunker_version": "v1",
            },
            "chunk_size_chars",
        ),
        (
            {
                "chunk_size_chars": 100,
                "chunk_overlap_chars": False,
                "chunker_version": "v1",
            },
            "chunk_overlap_chars",
        ),
        (
            {
                "chunk_size_chars": 100,
                "chunk_overlap_chars": 100,
                "chunker_version": "v1",
            },
            "less than",
        ),
        (
            {
                "chunk_size_chars": 100,
                "chunk_overlap_chars": 10,
                "chunker_version": "  ",
            },
            "chunker_version",
        ),
    ],
)
def test_chunking_config_from_payload_rejects_invalid(payload, match):
    with pytest.raises(ValueError, match=match):
        ChunkingConfig.from_payload(payload)


def test_embedding_config_from_env_and_payload(monkeypatch):
    for name in ("EMBEDDING_MODEL", "EMBEDDING_DIMENSIONS", "EMBEDDER_VERSION"):
        monkeypatch.delenv(name, raising=False)

    cfg = EmbeddingConfig.from_env()
    assert cfg == EmbeddingConfig(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        dimensions=384,
        version="sentence-transformers-v1",
    )
    assert EmbeddingConfig.from_payload(cfg.as_payload()) == cfg


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        (None, "must be an object"),
        ({"embedding_model": "m"}, "missing keys"),
        (
            {
                "embedding_model": "m",
                "embedding_dimension": 384,
                "embedder_version": "v1",
                "extra": 1,
            },
            "unexpected keys",
        ),
        (
            {
                "embedding_model": "m",
                "embedding_dimension": True,
                "embedder_version": "v1",
            },
            "embedding_dimension",
        ),
        (
            {
                "embedding_model": "m",
                "embedding_dimension": 0,
                "embedder_version": "v1",
            },
            "embedding_dimension",
        ),
        (
            {
                "embedding_model": " ",
                "embedding_dimension": 384,
                "embedder_version": "v1",
            },
            "embedding_model",
        ),
    ],
)
def test_embedding_config_from_payload_rejects_invalid(payload, match):
    with pytest.raises(ValueError, match=match):
        EmbeddingConfig.from_payload(payload)
