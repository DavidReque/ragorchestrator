import math
import os
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from rag_worker_shared.config import DEFAULT_EMBEDDING_MODEL

from .config import EmbeddingConfig


@dataclass(frozen=True)
class EmbeddedChunk:
    chunk_index: int
    content_hash: str
    vector: tuple[float, ...]


class EmbeddingProvider(Protocol):
    def embed(
        self, texts: tuple[str, ...], config: EmbeddingConfig
    ) -> tuple[tuple[float, ...], ...]:
        raise NotImplementedError


def validate_embeddings(
    vectors: tuple[tuple[float, ...], ...],
    expected_count: int,
    expected_dimension: int,
) -> None:
    if len(vectors) != expected_count:
        raise ValueError(
            f"provider returned {len(vectors)} vectors, expected count {expected_count}"
        )
    for index, vector in enumerate(vectors):
        if len(vector) != expected_dimension:
            raise ValueError(
                f"vector {index} has dimension {len(vector)}, "
                f"expected {expected_dimension}"
            )
        for value in vector:
            if math.isnan(value) or math.isinf(value):
                raise ValueError(
                    f"vector {index} contains NaN or infinite values"
                )


class ProviderError(Exception):
    """Permanent provider error for incompatible model output."""


def load_sentence_transformer(model_name: str, cache_folder: str) -> Any:
    try:
        from sentence_transformers import SentenceTransformer
    except ImportError as exc:
        raise ProviderError("sentence-transformers is not installed") from exc

    return SentenceTransformer(model_name, cache_folder=cache_folder)


class SentenceTransformerProvider:
    def __init__(
        self,
        batch_size: int,
        model_name: str = DEFAULT_EMBEDDING_MODEL,
        model_factory: Callable[[str, str], Any] | None = None,
    ) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self._batch_size = batch_size
        self._model_name = model_name

        cache_folder = os.getenv(
            "SENTENCE_TRANSFORMERS_HOME", "/opt/model-cache"
        )
        factory = model_factory or load_sentence_transformer
        self._model = factory(model_name, cache_folder)

    def embed(
        self, texts: tuple[str, ...], config: EmbeddingConfig
    ) -> tuple[tuple[float, ...], ...]:
        if config.model_name != self._model_name:
            raise ProviderError(
                f"task model {config.model_name!r} does not match configured model {self._model_name!r}"
            )
        import numpy as np

        vectors = self._model.encode(
            list(texts),
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )

        return tuple(
            tuple(float(v) for v in row) for row in np.asarray(vectors)
        )
