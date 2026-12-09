import math
import sys

import pytest

from app.config import RerankConfig
from app.reranker import (
    CrossEncoderRerankerProvider,
    RerankerError,
)


CONFIG = RerankConfig(
    model_name="cross-encoder/ms-marco-MiniLM-L-6-v2",
    max_candidates=50,
)


class FakeCrossEncoder:
    def __init__(self, scores=None):
        self.scores = scores
        self.predict_calls = []

    def predict(self, pairs, **kwargs):
        self.predict_calls.append((list(pairs), kwargs))
        if self.scores is not None:
            return self.scores
        return [0.0 for _ in pairs]


def reranker_with(model, config=CONFIG):
    return CrossEncoderRerankerProvider(
        config,
        "/opt/model-cache",
        model_factory=lambda model_name, cache_folder: model,
    )


def test_reranker_loads_configured_model_from_cache_folder():
    loaded = []

    def factory(model_name, cache_folder):
        loaded.append((model_name, cache_folder))
        return FakeCrossEncoder()

    CrossEncoderRerankerProvider(
        CONFIG, "/opt/model-cache", model_factory=factory
    )

    assert loaded == [
        ("cross-encoder/ms-marco-MiniLM-L-6-v2", "/opt/model-cache")
    ]


def test_score_empty_documents_skips_model():
    model = FakeCrossEncoder()

    scores = reranker_with(model).score("consulta", ())

    assert scores == ()
    assert model.predict_calls == []


def test_score_normalizes_logits_including_extremes_without_overflow():
    model = FakeCrossEncoder(scores=[0.0, 2.0, -2.0, 1000.0, -1000.0])

    scores = reranker_with(model).score(
        "consulta", ("d1", "d2", "d3", "d4", "d5")
    )

    assert model.predict_calls == [
        (
            [
                ("consulta", "d1"),
                ("consulta", "d2"),
                ("consulta", "d3"),
                ("consulta", "d4"),
                ("consulta", "d5"),
            ],
            {"show_progress_bar": False},
        )
    ]
    assert len(scores) == 5
    assert all(isinstance(score, float) and math.isfinite(score) for score in scores)
    assert all(0.0 <= score <= 1.0 for score in scores)
    assert scores[0] == pytest.approx(0.5)
    assert scores[1] == pytest.approx(1.0 / (1.0 + math.exp(-2.0)))
    assert scores[2] == pytest.approx(1.0 / (1.0 + math.exp(2.0)))
    assert scores[3] == 1.0
    assert scores[4] == 0.0


def test_wrong_score_count_is_rejected():
    model = FakeCrossEncoder(scores=[0.5])

    with pytest.raises(RerankerError, match="scores"):
        reranker_with(model).score("consulta", ("d1", "d2"))


@pytest.mark.parametrize("bad_value", [math.nan, math.inf, -math.inf])
def test_non_finite_scores_are_rejected(bad_value):
    model = FakeCrossEncoder(scores=[0.5, bad_value])

    with pytest.raises(RerankerError, match="NaN or infinite"):
        reranker_with(model).score("consulta", ("d1", "d2"))


def test_default_loader_reports_missing_sentence_transformers(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)

    with pytest.raises(RerankerError, match="sentence-transformers"):
        CrossEncoderRerankerProvider(CONFIG, "/opt/model-cache")
