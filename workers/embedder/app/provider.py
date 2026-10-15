import math
import os
from dataclasses import dataclass
from typing import Protocol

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


class SentenceTransformerProvider:
    def __init__(self, batch_size: int) -> None:
        if batch_size <= 0:
            raise ValueError("batch_size must be positive")
        self._batch_size = batch_size

        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise ProviderError(
                "sentence-transformers is not installed"
            ) from exc

        cache_folder = os.getenv(
            "SENTENCE_TRANSFORMERS_HOME", "/opt/model-cache"
        )
        self._model = SentenceTransformer(
            "sentence-transformers/all-MiniLM-L6-v2",
            cache_folder=cache_folder,
        )

    def embed(
        self, texts: tuple[str, ...], config: EmbeddingConfig
    ) -> tuple[tuple[float, ...], ...]:
        import numpy as np

        vectors = self._model.encode(
            list(texts),
            batch_size=self._batch_size,
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )

        result = tuple(
            tuple(float(v) for v in row) for row in np.asarray(vectors)
        )
        validate_embeddings(result, len(texts), config.dimensions)

        return result
