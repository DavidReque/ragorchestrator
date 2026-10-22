import math
import sys

import pytest

from app.config import EmbeddingConfig
from app.provider import (
    ProviderError,
    QueryTooLongError,
    SentenceTransformerQueryProvider,
)


CONFIG = EmbeddingConfig(
    model_name="sentence-transformers/all-MiniLM-L6-v2",
    dimensions=384,
    version="sentence-transformers-v1",
)


class FakeTokenizer:
    def __init__(self, token_count):
        self.token_count = token_count
        self.calls = []

    def encode(self, text, add_special_tokens=True):
        self.calls.append((text, add_special_tokens))
        return [101] * self.token_count


class FakeSentenceModel:
    def __init__(
        self,
        *,
        max_seq_length=256,
        token_count=3,
        vectors=None,
        dimensions=384,
    ):
        self.max_seq_length = max_seq_length
        self.tokenizer = FakeTokenizer(token_count)
        self.vectors = vectors
        self.dimensions = dimensions
        self.encode_calls = []

    def encode(self, sentences, **kwargs):
        self.encode_calls.append((list(sentences), kwargs))
        if self.vectors is not None:
            return self.vectors
        return [[0.25] * self.dimensions for _ in sentences]


def provider_with(model, config=CONFIG):
    return SentenceTransformerQueryProvider(
        config,
        "/opt/model-cache",
        model_factory=lambda model_name, cache_folder: model,
    )


def test_provider_loads_configured_model_from_cache_folder():
    loaded = []

    def factory(model_name, cache_folder):
        loaded.append((model_name, cache_folder))
        return FakeSentenceModel()

    SentenceTransformerQueryProvider(
        CONFIG, "/opt/model-cache", model_factory=factory
    )

    assert loaded == [
        ("sentence-transformers/all-MiniLM-L6-v2", "/opt/model-cache")
    ]


def test_embed_query_encodes_original_query_and_returns_384_floats():
    model = FakeSentenceModel()

    vector = provider_with(model).embed_query("como se procesa el documento")

    assert model.encode_calls == [
        (
            ["como se procesa el documento"],
            {
                "normalize_embeddings": True,
                "convert_to_numpy": True,
                "show_progress_bar": False,
            },
        )
    ]
    assert len(vector) == 384
    assert all(isinstance(value, float) for value in vector)
    assert vector == tuple([0.25] * 384)


def test_token_count_includes_special_tokens():
    model = FakeSentenceModel(token_count=3)

    provider_with(model).embed_query("hola")

    assert model.tokenizer.calls == [("hola", True)]


def test_query_at_max_sequence_length_is_accepted():
    model = FakeSentenceModel(max_seq_length=256, token_count=256)

    vector = provider_with(model).embed_query("consulta")

    assert len(vector) == 384


def test_query_over_max_sequence_length_is_rejected_before_encoding():
    model = FakeSentenceModel(max_seq_length=256, token_count=257)

    with pytest.raises(QueryTooLongError, match="257 tokens"):
        provider_with(model).embed_query("consulta")

    assert model.encode_calls == []


def test_wrong_vector_dimension_is_rejected():
    model = FakeSentenceModel(vectors=[[0.1] * 383])

    with pytest.raises(ProviderError, match="dimension"):
        provider_with(model).embed_query("consulta")


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf])
def test_non_finite_values_are_rejected(bad_value):
    vector = [0.1] * 384
    vector[5] = bad_value
    model = FakeSentenceModel(vectors=[vector])

    with pytest.raises(ProviderError, match="NaN or infinite"):
        provider_with(model).embed_query("consulta")


def test_wrong_number_of_vectors_is_rejected():
    model = FakeSentenceModel(vectors=[[0.1] * 384, [0.2] * 384])

    with pytest.raises(ProviderError, match="2 vectors"):
        provider_with(model).embed_query("consulta")


def test_default_loader_reports_missing_sentence_transformers(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)

    with pytest.raises(ProviderError, match="sentence-transformers"):
        SentenceTransformerQueryProvider(CONFIG, "/opt/model-cache")
