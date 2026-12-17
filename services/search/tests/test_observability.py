from dataclasses import replace
from io import StringIO
import json
import logging
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.answer import AnswerService
from app.api import create_app
from app.config import EmbeddingConfig, LLMConfig, Settings
from app.metrics import SearchMetrics
from app.logging_utils import HEADER_REQUEST_ID, normalize_path, resolve_request_id
from app.repository import SearchResult
from app.service import SearchQuery


class _FakeSearch:
    def __init__(self, results):
        self._results = tuple(results)

    def search(self, params: SearchQuery):
        return self._results


class _FakeLLM:
    def __init__(self, response="respuesta [1]", error=None):
        self._response = response
        self._error = error

    def complete(self, system_prompt, user_prompt):
        if self._error is not None:
            raise self._error
        return self._response


def _sample_result() -> SearchResult:
    return SearchResult(
        document_id=uuid4(),
        filename="manual.pdf",
        chunk_index=0,
        page_start=1,
        page_end=1,
        content="contenido de prueba",
        score=0.9,
    )


def test_resolve_request_id_accepts_valid_and_replaces_invalid():
    assert HEADER_REQUEST_ID == "X-Request-ID"
    assert resolve_request_id("req-abc_123.45") == "req-abc_123.45"
    assert resolve_request_id("  req-1  ") == "req-1"
    assert resolve_request_id("a" * 128) == "a" * 128

    for raw in (None, "", "   ", "bad\r\nid", "has space", "a" * 129):
        resolved = resolve_request_id(raw)
        parsed = UUID(resolved)
        assert parsed.version == 4


def test_normalize_path():
    assert normalize_path("/internal/search") == "/internal/search"
    assert normalize_path("/internal/answer") == "/internal/answer"
    assert normalize_path("/healthz") == "/healthz"
    assert normalize_path("/readyz") == "/readyz"
    assert normalize_path("/metrics") == "/metrics"
    assert normalize_path("/unknown/path") == "other"


def test_search_metrics_renders_prometheus_text():
    metrics = SearchMetrics()
    metrics.observe_http_request("POST", "/internal/search", 200, 0.15)
    metrics.observe_llm_request("ok", 0.4)

    rendered = metrics.render()
    expected_lines = [
        "# TYPE rag_search_http_requests_total counter",
        'rag_search_http_requests_total{method="POST",path="/internal/search",status="200"} 1',
        "# TYPE rag_search_http_request_duration_seconds histogram",
        'rag_search_http_request_duration_seconds_bucket{method="POST",path="/internal/search",le="0.1"} 0',
        'rag_search_http_request_duration_seconds_bucket{method="POST",path="/internal/search",le="0.25"} 1',
        'rag_search_http_request_duration_seconds_bucket{method="POST",path="/internal/search",le="30"} 1',
        'rag_search_http_request_duration_seconds_bucket{method="POST",path="/internal/search",le="+Inf"} 1',
        'rag_search_http_request_duration_seconds_sum{method="POST",path="/internal/search"} 0.15',
        'rag_search_http_request_duration_seconds_count{method="POST",path="/internal/search"} 1',
        "# TYPE rag_search_llm_requests_total counter",
        'rag_search_llm_requests_total{outcome="ok"} 1',
        "# TYPE rag_search_llm_duration_seconds histogram",
        'rag_search_llm_duration_seconds_bucket{le="0.25"} 0',
        'rag_search_llm_duration_seconds_bucket{le="0.5"} 1',
        'rag_search_llm_duration_seconds_bucket{le="+Inf"} 1',
        "rag_search_llm_duration_seconds_sum 0.4",
        "rag_search_llm_duration_seconds_count 1",
    ]
    for line in expected_lines:
        assert line in rendered


def test_answer_service_records_llm_outcomes():
    tenant_id = uuid4()
    metrics = SearchMetrics()
    results = (_sample_result(),)

    # Empty retrieval should not call LLM or record LLM metrics.
    empty_service = AnswerService(_FakeSearch(()), _FakeLLM(), 5, metrics=metrics)
    empty_result = empty_service.answer(
        SearchQuery(tenant_id=tenant_id, query="consulta", limit=5)
    )
    assert empty_result.answer is None
    assert "rag_search_llm_duration_seconds_count 0" in metrics.render()

    ok_service = AnswerService(_FakeSearch(results), _FakeLLM(response="dato [1]"), 5, metrics=metrics)
    ok_result = ok_service.answer(
        SearchQuery(tenant_id=tenant_id, query="consulta", limit=5)
    )
    assert ok_result.answer == "dato [1]"

    invalid_service = AnswerService(_FakeSearch(results), _FakeLLM(response="sin citas"), 5, metrics=metrics)
    invalid_result = invalid_service.answer(
        SearchQuery(tenant_id=tenant_id, query="consulta", limit=5)
    )
    assert invalid_result.answer is None

    error_service = AnswerService(
        _FakeSearch(results),
        _FakeLLM(error=RuntimeError("llm down")),
        5,
        metrics=metrics,
    )
    with pytest.raises(RuntimeError, match="llm down"):
        error_service.answer(
            SearchQuery(tenant_id=tenant_id, query="consulta", limit=5)
        )

    rendered = metrics.render()
    assert 'rag_search_llm_requests_total{outcome="ok"} 1' in rendered
    assert 'rag_search_llm_requests_total{outcome="invalid_citations"} 1' in rendered
    assert 'rag_search_llm_requests_total{outcome="error"} 1' in rendered
    assert "rag_search_llm_duration_seconds_count 3" in rendered


class _FakeRepo:
    def __init__(self, results):
        self._results = tuple(results)

    def tenant_is_active(self, tenant_id):
        return True

    def search(
        self,
        tenant_id,
        vector,
        limit,
        model_name,
        embedder_version,
        document_ids=None,
        min_score=None,
        metadata_filter=None,
    ):
        return self._results

    def ping(self):
        return None


class _FakeQueryProvider:
    def embed_query(self, query):
        return (0.25,) * 384


class _FakeChatProvider:
    def complete(self, system_prompt, user_prompt):
        return "respuesta [1]"

    def close(self):
        pass


def _api_settings() -> Settings:
    return replace(
        Settings(
            database_url="postgres://db/rag",
            http_addr=":8090",
            embedding=EmbeddingConfig(
                model_name="sentence-transformers/all-MiniLM-L6-v2",
                dimensions=384,
                version="sentence-transformers-v1",
            ),
            sentence_transformers_home="/opt/model-cache",
        ),
        llm=LLMConfig(
            backend="local",
            base_url="http://llm:11434/v1",
            model="test-model",
            api_key=None,
            timeout_seconds=10.0,
        ),
    )


def _capture_logger(name: str) -> tuple[logging.Logger, StringIO]:
    stream = StringIO()
    logger = logging.getLogger(name)
    logger.handlers.clear()
    logger.setLevel(logging.INFO)
    logger.propagate = False
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    return logger, stream


def test_internal_search_echoes_valid_request_id_and_logs_json():
    chunk_text = "sensitive chunk content"
    repo = _FakeRepo(
        (
            SearchResult(
                document_id=uuid4(),
                filename="manual.pdf",
                chunk_index=0,
                page_start=1,
                page_end=1,
                content=chunk_text,
                score=0.9,
            ),
        )
    )
    metrics = SearchMetrics()
    logger, log_stream = _capture_logger("test.search.observability")
    client = TestClient(
        create_app(
            _api_settings(),
            repo,
            _FakeQueryProvider(),
            _FakeChatProvider(),
            metrics=metrics,
            logger=logger,
        )
    )

    response = client.post(
        "/internal/search",
        headers={HEADER_REQUEST_ID: "req-123"},
        json={"tenant_id": str(uuid4()), "query": "secret query text", "limit": 5},
    )

    assert response.status_code == 200
    assert response.headers[HEADER_REQUEST_ID] == "req-123"

    raw_log = log_stream.getvalue().strip()
    assert "secret query text" not in raw_log
    assert chunk_text not in raw_log

    record = json.loads(raw_log)
    assert record["request_id"] == "req-123"
    assert record["method"] == "POST"
    assert record["path"] == "/internal/search"
    assert record["status"] == 200
    assert record["duration_ms"] >= 0


def test_internal_answer_generates_request_id_and_exposes_metrics():
    repo = _FakeRepo((_sample_result(),))
    metrics = SearchMetrics()
    logger, _ = _capture_logger("test.answer.observability")
    client = TestClient(
        create_app(
            _api_settings(),
            repo,
            _FakeQueryProvider(),
            _FakeChatProvider(),
            metrics=metrics,
            logger=logger,
        )
    )

    answer_response = client.post(
        "/internal/answer",
        json={"tenant_id": str(uuid4()), "query": "consulta", "limit": 5},
    )
    assert answer_response.status_code == 200
    generated_id = answer_response.headers[HEADER_REQUEST_ID]
    assert UUID(generated_id).version == 4

    metrics_response = client.get("/metrics")
    assert metrics_response.status_code == 200
    assert metrics_response.headers["content-type"] == "text/plain; version=0.0.4; charset=utf-8"

    body = metrics_response.text
    assert 'rag_search_http_requests_total{method="POST",path="/internal/answer",status="200"} 1' in body
    assert 'rag_search_llm_requests_total{outcome="ok"} 1' in body
    assert 'path="/metrics"' not in body


def test_unknown_path_normalizes_to_other_in_metrics():
    repo = _FakeRepo(())
    metrics = SearchMetrics()
    logger, _ = _capture_logger("test.unknown.observability")
    client = TestClient(
        create_app(
            _api_settings(),
            repo,
            _FakeQueryProvider(),
            _FakeChatProvider(),
            metrics=metrics,
            logger=logger,
        )
    )

    not_found = client.get("/does-not-exist")
    assert not_found.status_code == 404

    metrics_response = client.get("/metrics")
    assert metrics_response.status_code == 200
    body = metrics_response.text
    assert 'rag_search_http_requests_total{method="GET",path="other",status="404"} 1' in body
    assert "/does-not-exist" not in body
