import math

import pytest

from app.config import EmbeddingConfig
from app.provider import (
    EmbeddedChunk,
    EmbeddingProvider,
    ProviderError,
    SentenceTransformerProvider,
    validate_embeddings,
)


EMBEDDING = EmbeddingConfig(
    model_name="sentence-transformers/all-MiniLM-L6-v2",
    dimensions=3,
    version="sentence-transformers-v1",
)


class FakeProvider:
    def __init__(self):
        self.calls = []

    def embed(self, texts, config):
        self.calls.append((texts, config))
        return tuple(tuple(0.5 for _ in range(config.dimensions)) for _ in texts)


def test_fake_provider_preserves_order_and_count():
    provider = FakeProvider()
    texts = ("first", "second", "third")

    vectors = provider.embed(texts, EMBEDDING)

    assert len(vectors) == 3
    assert provider.calls[0][0] == texts
    assert provider.calls[0][1] is EMBEDDING


def test_embedded_chunk_is_frozen():
    chunk = EmbeddedChunk(
        chunk_index=0,
        content_hash="a" * 64,
        vector=(0.1, 0.2, 0.3),
    )

    assert chunk.chunk_index == 0
    assert chunk.content_hash == "a" * 64
    assert chunk.vector == (0.1, 0.2, 0.3)
    with pytest.raises(AttributeError):
        chunk.chunk_index = 1


def test_embedding_provider_protocol_accepts_fake():
    provider: EmbeddingProvider = FakeProvider()

    result = provider.embed(("hello",), EMBEDDING)

    assert len(result) == 1
    assert len(result[0]) == 3


class TestValidateEmbeddings:
    def test_valid(self):
        vectors = ((0.1, 0.2, 0.3), (0.4, 0.5, 0.6))
        validate_embeddings(vectors, 2, 3)

    def test_wrong_count(self):
        with pytest.raises(ValueError, match="count"):
            validate_embeddings(((0.1, 0.2, 0.3),), 2, 3)

    def test_wrong_dimension(self):
        with pytest.raises(ValueError, match="dimension"):
            validate_embeddings(((0.1, 0.2),), 1, 3)

    def test_nan_rejected(self):
        with pytest.raises(ValueError, match="NaN or infinite"):
            validate_embeddings(((0.1, math.nan, 0.3),), 1, 3)

    def test_inf_rejected(self):
        with pytest.raises(ValueError, match="NaN or infinite"):
            validate_embeddings(((0.1, math.inf, 0.3),), 1, 3)

    def test_negative_inf_rejected(self):
        with pytest.raises(ValueError, match="NaN or infinite"):
            validate_embeddings(((0.1, -math.inf, 0.3),), 1, 3)


def test_sentence_transformer_provider_loads_configured_model_and_checks_task_model():
    loaded = []

    class FakeModel:
        def encode(self, texts, **kwargs):
            return [[0.1, 0.2, 0.3] for _ in texts]

    def fake_factory(model_name, cache_folder):
        loaded.append((model_name, cache_folder))
        return FakeModel()

    provider = SentenceTransformerProvider(
        batch_size=8,
        model_name="BAAI/bge-small-en-v1.5",
        model_factory=fake_factory,
    )

    assert len(loaded) == 1
    assert loaded[0][0] == "BAAI/bge-small-en-v1.5"

    matching = EmbeddingConfig(
        model_name="BAAI/bge-small-en-v1.5",
        dimensions=3,
        version="bge-v1",
    )
    assert provider.embed(("hola",), matching) == ((0.1, 0.2, 0.3),)

    mismatched = EmbeddingConfig(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        dimensions=3,
        version="v1",
    )
    with pytest.raises(ProviderError, match="model"):
        provider.embed(("hola",), mismatched)
