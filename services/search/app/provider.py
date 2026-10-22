import math
from collections.abc import Callable
from typing import Any, Protocol

from .config import EmbeddingConfig


class QueryTooLongError(ValueError):
    pass


class ProviderError(RuntimeError):
    pass


class QueryEmbeddingProvider(Protocol):
    def embed_query(self, query: str) -> tuple[float, ...]:
        raise NotImplementedError


ModelFactory = Callable[[str, str], Any]


def load_sentence_transformer(model_name: str, cache_folder: str) -> Any:
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise ProviderError("sentence-transformers is not installed") from exc
    return SentenceTransformer(model_name, cache_folder=cache_folder)


class SentenceTransformerQueryProvider:
    def __init__(
        self,
        config: EmbeddingConfig,
        cache_folder: str,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self._config = config
        factory = model_factory or load_sentence_transformer
        self._model = factory(config.model_name, cache_folder)

    def embed_query(self, query: str) -> tuple[float, ...]:
        self._reject_long_query(query)
        vectors = self._model.encode(
            [query],
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        vector = _single_vector(vectors)
        _validate_vector(vector, self._config.dimensions)
        return vector

    def _reject_long_query(self, query: str) -> None:
        token_count = len(
            self._model.tokenizer.encode(query, add_special_tokens=True)
        )
        limit = self._model.max_seq_length
        if token_count > limit:
            raise QueryTooLongError(
                f"query has {token_count} tokens; maximum is {limit}"
            )


def _single_vector(vectors: Any) -> tuple[float, ...]:
    try:
        count = len(vectors)
        if count != 1:
            raise ProviderError(
                f"provider returned {count} vectors, expected 1"
            )
        return tuple(float(value) for value in vectors[0])
    except (TypeError, ValueError) as exc:
        raise ProviderError("provider returned a malformed vector") from exc


def _validate_vector(vector: tuple[float, ...], dimensions: int) -> None:
    if len(vector) != dimensions:
        raise ProviderError(
            f"vector has dimension {len(vector)}, expected {dimensions}"
        )
    if not all(math.isfinite(value) for value in vector):
        raise ProviderError("vector contains NaN or infinite values")
