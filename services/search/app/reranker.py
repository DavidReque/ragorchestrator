import math
from collections.abc import Callable
from typing import Any, Protocol

from .config import RerankConfig


class RerankerUnavailableError(RuntimeError):
    """Raised when reranking is requested but no reranker is configured."""


class RerankerError(RuntimeError):
    """Raised when loading or running the cross-encoder reranker fails."""


class RerankerProvider(Protocol):
    """Scores (query, document) pairs into normalized relevance scores in [0, 1]."""

    def score(self, query: str, documents: tuple[str, ...]) -> tuple[float, ...]:
        raise NotImplementedError


ModelFactory = Callable[[str, str], Any]


def load_cross_encoder(model_name: str, cache_folder: str) -> Any:
    """Load a SentenceTransformers CrossEncoder model using the configured cache."""
    try:
        from sentence_transformers import CrossEncoder
    except ImportError as exc:
        raise RerankerError("sentence-transformers is not installed") from exc
    return CrossEncoder(model_name, cache_folder=cache_folder)


class CrossEncoderRerankerProvider:
    """Local CrossEncoder reranker with sigmoid-normalized relevance scores."""

    def __init__(
        self,
        config: RerankConfig,
        cache_folder: str,
        model_factory: ModelFactory | None = None,
    ) -> None:
        self._config = config
        factory = model_factory or load_cross_encoder
        self._model = factory(config.model_name, cache_folder)

    def score(self, query: str, documents: tuple[str, ...]) -> tuple[float, ...]:
        if not documents:
            return ()
        pairs = [(query, doc) for doc in documents]
        raw_scores = self._model.predict(pairs, show_progress_bar=False)
        logits = _validate_scores(raw_scores, len(documents))
        return tuple(_sigmoid(value) for value in logits)


def _validate_scores(raw_scores: Any, expected_count: int) -> tuple[float, ...]:
    try:
        scores = tuple(float(value) for value in raw_scores)
    except (TypeError, ValueError) as exc:
        raise RerankerError("reranker returned malformed scores") from exc
    if len(scores) != expected_count:
        raise RerankerError(
            f"reranker returned {len(scores)} scores, expected {expected_count}"
        )
    if not all(math.isfinite(value) for value in scores):
        raise RerankerError("reranker scores contain NaN or infinite values")
    return scores


def _sigmoid(value: float) -> float:
    if value >= 0:
        return 1.0 / (1.0 + math.exp(-value))
    exp_val = math.exp(value)
    return exp_val / (1.0 + exp_val)
