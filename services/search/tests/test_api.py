import json
from dataclasses import replace
from uuid import UUID, uuid4

import psycopg_pool
import pytest
from fastapi.testclient import TestClient

from app.config import (
    AnswerContextConfig,
    EmbeddingConfig,
    LLMConfig,
    RerankConfig,
    Settings,
)
from app.llm import LLMProviderError
from app.provider import QueryTooLongError
from app.repository import ChunkRecord, SearchResult
from app.api import create_app


SETTINGS = Settings(
    database_url="postgres://db/rag",
    http_addr=":8090",
    embedding=EmbeddingConfig(
        model_name="sentence-transformers/all-MiniLM-L6-v2",
        dimensions=384,
        version="sentence-transformers-v1",
    ),
    sentence_transformers_home="/opt/model-cache",
)
TENANT_ID = uuid4()
RESULT = SearchResult(
    document_id=UUID("c2c29569-3678-47c6-80dc-b84bc8bdf094"),
    filename="manual.pdf",
    chunk_index=2,
    page_start=3,
    page_end=4,
    content="texto del chunk",
    score=0.82,
)
LLM_CONFIG = LLMConfig(
    backend="local",
    base_url="http://llm:11434/v1",
    model="test-model",
    api_key=None,
    timeout_seconds=10.0,
)
ANSWER_SETTINGS = replace(SETTINGS, llm=LLM_CONFIG)
DEFAULT_PROVIDER = object()


class FakeRepository:
    def __init__(
        self,
        *,
        active=True,
        ping_error=None,
        search_error=None,
        results=(RESULT,),
        neighbor_records=(),
        neighbor_error=None,
    ):
        self.active = active
        self.ping_error = ping_error
        self.search_error = search_error
        self.results = results
        self.neighbor_records = tuple(neighbor_records)
        self.neighbor_error = neighbor_error
        self.search_calls = []
        self.hybrid_calls = []
        self.neighbor_calls = []

    def tenant_is_active(self, tenant_id):
        return self.active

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
        self.search_calls.append(
            (
                tenant_id,
                vector,
                limit,
                model_name,
                embedder_version,
                document_ids,
                min_score,
                metadata_filter,
            )
        )
        if self.search_error is not None:
            raise self.search_error
        return self.results

    def search_hybrid(
        self,
        tenant_id,
        query_text,
        vector,
        limit,
        model_name,
        embedder_version,
        document_ids=None,
        min_score=None,
        metadata_filter=None,
    ):
        self.hybrid_calls.append(
            (
                tenant_id,
                query_text,
                vector,
                limit,
                model_name,
                embedder_version,
                document_ids,
                min_score,
                metadata_filter,
            )
        )
        if self.search_error is not None:
            raise self.search_error
        return self.results

    def ping(self):
        if self.ping_error is not None:
            raise self.ping_error

    def fetch_chunks_by_indices(self, tenant_id, keys):
        key_tuple = tuple(keys)
        self.neighbor_calls.append((tenant_id, key_tuple))
        if self.neighbor_error is not None:
            raise self.neighbor_error
        by_key = {(r.document_id, r.chunk_index): r for r in self.neighbor_records}
        return tuple(by_key[key] for key in dict.fromkeys(key_tuple) if key in by_key)


class FakeProvider:
    def __init__(self, *, error=None):
        self.error = error
        self.queries = []

    def embed_query(self, query):
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return (0.25,) * 384


class FakeChatProvider:
    def __init__(self, *, response="respuesta [1]", error=None, stream_chunks=None):
        self.response = response
        self.error = error
        self.stream_chunks = (
            tuple(stream_chunks) if stream_chunks is not None else (response,)
        )
        self.system_prompts = []
        self.user_prompts = []

    def complete(self, system_prompt, user_prompt):
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        if self.error is not None:
            raise self.error
        return self.response

    def stream_complete(self, system_prompt, user_prompt):
        self.system_prompts.append(system_prompt)
        self.user_prompts.append(user_prompt)
        if self.error is not None:
            raise self.error
        return iter(self.stream_chunks)

    def close(self):
        pass


class FakeReranker:
    def __init__(self, scores=None, error=None):
        self.scores = scores
        self.error = error
        self.calls = []

    def score(self, query, documents):
        self.calls.append((query, tuple(documents)))
        if self.error is not None:
            raise self.error
        if self.scores is not None:
            return self.scores
        return tuple(0.9 - (idx * 0.1) for idx in range(len(documents)))


def client_for(
    repository=None,
    provider=DEFAULT_PROVIDER,
    chat_provider=None,
    settings=SETTINGS,
    reranker=None,
):
    repository = repository or FakeRepository()
    if provider is DEFAULT_PROVIDER:
        provider = FakeProvider()
    return TestClient(
        create_app(
            settings,
            repository,
            provider,
            chat_provider,
            reranker=reranker,
        )
    )


def test_search_returns_results_with_expected_fields():
    client = client_for()

    response = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta", "limit": 5},
    )

    assert response.status_code == 200
    assert response.json() == {
        "results": [
            {
                "document_id": str(RESULT.document_id),
                "filename": "manual.pdf",
                "chunk_index": 2,
                "page_start": 3,
                "page_end": 4,
                "content": "texto del chunk",
                "score": 0.82,
            }
        ]
    }


def test_search_uses_default_limit():
    repository = FakeRepository()
    client = client_for(repository=repository)

    response = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )

    assert response.status_code == 200
    assert repository.search_calls[0][2] == 10


def test_search_rejects_extra_fields_wrong_types_limits_and_empty_query():
    client = client_for()
    invalid_bodies = (
        {"tenant_id": str(TENANT_ID), "query": "x", "extra": True},
        {"tenant_id": str(TENANT_ID), "query": 12},
        {"tenant_id": str(TENANT_ID), "query": "x", "limit": 0},
        {"tenant_id": str(TENANT_ID), "query": "x", "limit": 51},
        {"tenant_id": str(TENANT_ID), "query": "   "},
        {"tenant_id": "not-a-uuid", "query": "x"},
    )

    for body in invalid_bodies:
        response = client.post("/internal/search", json=body)
        assert response.status_code == 400
        assert response.json() == {"error": "bad_request"}


def test_query_too_long_maps_to_bad_request():
    client = client_for(provider=FakeProvider(error=QueryTooLongError("too long")))

    response = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "larga"},
    )

    assert response.status_code == 400
    assert response.json() == {"error": "bad_request"}


def test_inactive_tenant_maps_to_not_found():
    client = client_for(repository=FakeRepository(active=False))

    response = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )

    assert response.status_code == 404
    assert response.json() == {"error": "tenant_inactive"}


@pytest.mark.parametrize(
    "repository,provider,error_message",
    [
        (
            FakeRepository(search_error=RuntimeError("database secret")),
            FakeProvider(),
            "database secret",
        ),
        (
            FakeRepository(),
            FakeProvider(error=RuntimeError("model secret")),
            "model secret",
        ),
    ],
)
def test_dependency_errors_are_hidden_from_client(
    repository, provider, error_message
):
    response = client_for(repository=repository, provider=provider).post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )

    assert response.status_code == 503
    assert response.json() == {"error": "service_unavailable"}
    assert error_message not in response.text


def test_healthz_reports_live_process():
    response = client_for().get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_requires_model_and_database():
    database_client = client_for(
        repository=FakeRepository(ping_error=RuntimeError("database down"))
    )
    missing_model_client = client_for(provider=None)

    database_response = database_client.get("/readyz")
    model_response = missing_model_client.get("/readyz")

    assert database_response.status_code == 503
    assert database_response.json() == {"error": "not_ready"}
    assert model_response.status_code == 503
    assert model_response.json() == {"error": "not_ready"}


def test_readyz_succeeds_when_model_and_database_are_available():
    response = client_for().get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def answer_body(**overrides):
    body = {"tenant_id": str(TENANT_ID), "query": "consulta", "limit": 5}
    body.update(overrides)
    return body


def test_answer_returns_grounded_response_with_citations():
    response = client_for(
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body())

    assert response.status_code == 200
    assert response.json() == {
        "answer": "respuesta [1]",
        "citations": [
            {
                "id": 1,
                "document_id": str(RESULT.document_id),
                "filename": "manual.pdf",
                "chunk_index": 2,
                "page_start": 3,
                "page_end": 4,
                "content": "texto del chunk",
                "score": 0.82,
            }
        ],
    }


def test_answer_uses_default_limit_of_five():
    repository = FakeRepository()
    client_for(
        repository=repository,
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    ).post(
        "/internal/answer",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )

    assert repository.search_calls[0][2] == 5


def test_answer_without_results_returns_no_evidence():
    response = client_for(
        repository=FakeRepository(results=()),
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body())

    assert response.status_code == 200
    assert response.json() == {"answer": None, "citations": []}


def test_answer_without_valid_citation_returns_no_evidence():
    response = client_for(
        chat_provider=FakeChatProvider(response="sin cita"),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body())

    assert response.status_code == 200
    assert response.json() == {"answer": None, "citations": []}


def test_answer_rejects_invalid_bodies():
    invalid_bodies = (
        {"tenant_id": str(TENANT_ID), "query": "x", "extra": True},
        {"tenant_id": str(TENANT_ID), "query": 12},
        {"tenant_id": str(TENANT_ID), "query": "x", "limit": 0},
        {"tenant_id": str(TENANT_ID), "query": "x", "limit": 11},
        {"tenant_id": str(TENANT_ID), "query": "   "},
        {"tenant_id": "not-a-uuid", "query": "x"},
    )
    client = client_for(
        chat_provider=FakeChatProvider(), settings=ANSWER_SETTINGS
    )

    for body in invalid_bodies:
        response = client.post("/internal/answer", json=body)
        assert response.status_code == 400
        assert response.json() == {"error": "bad_request"}


def test_answer_query_too_long_maps_to_bad_request():
    response = client_for(
        provider=FakeProvider(error=QueryTooLongError("too long")),
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body())

    assert response.status_code == 400
    assert response.json() == {"error": "bad_request"}


def test_answer_inactive_tenant_maps_to_not_found():
    response = client_for(
        repository=FakeRepository(active=False),
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body())

    assert response.status_code == 404
    assert response.json() == {"error": "tenant_inactive"}


@pytest.mark.parametrize(
    "repository,chat_provider,error_message",
    [
        (
            FakeRepository(search_error=RuntimeError("database secret")),
            FakeChatProvider(),
            "database secret",
        ),
        (
            FakeRepository(),
            FakeChatProvider(error=RuntimeError("llm secret")),
            "llm secret",
        ),
    ],
)
def test_answer_dependency_errors_are_hidden(repository, chat_provider, error_message):
    response = client_for(
        repository=repository,
        chat_provider=chat_provider,
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body())

    assert response.status_code == 503
    assert response.json() == {"error": "service_unavailable"}
    assert error_message not in response.text


def test_answer_without_configured_llm_returns_service_unavailable():
    response = client_for(settings=SETTINGS).post(
        "/internal/answer", json=answer_body()
    )

    assert response.status_code == 503
    assert response.json() == {"error": "service_unavailable"}


def test_search_and_readiness_remain_available_without_configured_llm():
    client = client_for(settings=SETTINGS)

    search_response = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )
    ready_response = client.get("/readyz")

    assert search_response.status_code == 200
    assert ready_response.status_code == 200
    assert ready_response.json() == {"status": "ready"}


def test_readyz_succeeds_when_llm_provider_errors():
    response = client_for(
        chat_provider=FakeChatProvider(error=RuntimeError("llm down")),
        settings=ANSWER_SETTINGS,
    ).get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready"}


def test_search_accepts_and_deduplicates_document_ids():
    first_id = uuid4()
    second_id = uuid4()
    repository = FakeRepository()
    client = client_for(repository=repository)

    response = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "limit": 5,
            "document_ids": [str(first_id), str(second_id), str(first_id)],
        },
    )

    assert response.status_code == 200
    assert repository.search_calls[0][5] == (first_id, second_id)


def test_answer_accepts_and_deduplicates_document_ids():
    first_id = uuid4()
    second_id = uuid4()
    repository = FakeRepository()
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
    )

    response = client.post(
        "/internal/answer",
        json=answer_body(
            document_ids=[str(first_id), str(second_id), str(first_id)]
        ),
    )

    assert response.status_code == 200
    assert repository.search_calls[0][5] == (first_id, second_id)


@pytest.mark.parametrize(
    "invalid_document_ids",
    [
        [],
        ["not-a-uuid"],
        [""],
        [123],
        "not-a-list",
        [str(uuid4()) for _ in range(51)],
        [str(UUID("c2c29569-3678-47c6-80dc-b84bc8bdf094"))] * 51,
    ],
)
def test_search_and_answer_reject_invalid_document_ids(invalid_document_ids):
    client = client_for(
        chat_provider=FakeChatProvider(), settings=ANSWER_SETTINGS
    )

    search_resp = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "document_ids": invalid_document_ids,
        },
    )
    answer_resp = client.post(
        "/internal/answer",
        json=answer_body(document_ids=invalid_document_ids),
    )

    assert search_resp.status_code == 400
    assert search_resp.json() == {"error": "bad_request"}
    assert answer_resp.status_code == 400
    assert answer_resp.json() == {"error": "bad_request"}


@pytest.mark.parametrize("min_score", [0.0, 0.65, 1.0, 0, 1, None])
def test_search_and_answer_accept_valid_min_score(min_score):
    repository = FakeRepository()
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
    )

    search_resp = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "min_score": min_score,
        },
    )
    answer_resp = client.post(
        "/internal/answer",
        json=answer_body(min_score=min_score),
    )

    expected = float(min_score) if min_score is not None else None
    assert search_resp.status_code == 200
    assert answer_resp.status_code == 200
    assert repository.search_calls[0][6] == expected
    assert repository.search_calls[1][6] == expected


@pytest.mark.parametrize(
    "invalid_min_score",
    [-0.01, -1, 1.01, 2, "0.5", True, False, [0.5], {}],
)
def test_search_and_answer_reject_invalid_min_score(invalid_min_score):
    client = client_for(
        chat_provider=FakeChatProvider(), settings=ANSWER_SETTINGS
    )

    search_resp = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "min_score": invalid_min_score,
        },
    )
    answer_resp = client.post(
        "/internal/answer",
        json=answer_body(min_score=invalid_min_score),
    )

    assert search_resp.status_code == 400
    assert search_resp.json() == {"error": "bad_request"}
    assert answer_resp.status_code == 400
    assert answer_resp.json() == {"error": "bad_request"}


def test_lifespan_opens_and_closes_repository_even_if_chat_provider_close_fails():
    events = []

    class _RepositorySpy(FakeRepository):
        def open(self):
            events.append("repository.open")

        def close(self):
            events.append("repository.close")

    class _FailingCloseChatProvider(FakeChatProvider):
        def close(self):
            events.append("chat.close")
            raise RuntimeError("chat close boom")

    with pytest.raises(RuntimeError, match="chat close boom"):
        with TestClient(
            create_app(
                ANSWER_SETTINGS,
                _RepositorySpy(),
                FakeProvider(),
                _FailingCloseChatProvider(),
            )
        ):
            pass

    assert events == ["repository.open", "chat.close", "repository.close"]


def test_pool_timeout_maps_to_service_unavailable_and_not_ready():
    repository = FakeRepository(
        search_error=psycopg_pool.PoolTimeout("pool exhausted"),
        ping_error=psycopg_pool.PoolTimeout("pool exhausted"),
    )
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    )

    search_resp = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )
    answer_resp = client.post(
        "/internal/answer",
        json=answer_body(),
    )
    ready_resp = client.get("/readyz")

    assert search_resp.status_code == 503
    assert search_resp.json() == {"error": "service_unavailable"}
    assert "pool exhausted" not in search_resp.text

    assert answer_resp.status_code == 503
    assert answer_resp.json() == {"error": "service_unavailable"}
    assert "pool exhausted" not in answer_resp.text

    assert ready_resp.status_code == 503
    assert ready_resp.json() == {"error": "not_ready"}
    assert "pool exhausted" not in ready_resp.text


def test_internal_search_and_answer_accept_mode_omitted_null_semantic_hybrid():
    for raw_mode, expect_hybrid in (
        (None, False),
        ("semantic", False),
        ("hybrid", True),
    ):
        repository = FakeRepository()
        client = client_for(
            repository=repository,
            chat_provider=FakeChatProvider(response="respuesta [1]"),
            settings=ANSWER_SETTINGS,
        )
        search_payload = {"tenant_id": str(TENANT_ID), "query": "consulta"}
        answer_payload = answer_body()
        if raw_mode is not None:
            search_payload["mode"] = raw_mode
            answer_payload["mode"] = raw_mode

        search_resp = client.post("/internal/search", json=search_payload)
        answer_resp = client.post("/internal/answer", json=answer_payload)

        assert search_resp.status_code == 200
        assert answer_resp.status_code == 200
        if expect_hybrid:
            assert len(repository.hybrid_calls) == 2
            assert repository.search_calls == []
        else:
            assert len(repository.search_calls) == 2
            assert repository.hybrid_calls == []

    # Also verify explicit JSON null normalizes to semantic.
    repository = FakeRepository()
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
    )
    assert (
        client.post(
            "/internal/search",
            json={"tenant_id": str(TENANT_ID), "query": "consulta", "mode": None},
        ).status_code
        == 200
    )
    assert (
        client.post(
            "/internal/answer",
            json=answer_body(mode=None),
        ).status_code
        == 200
    )
    assert len(repository.search_calls) == 2
    assert repository.hybrid_calls == []


@pytest.mark.parametrize(
    "invalid_mode",
    ["", "HYBRID", " hybrid ", "lexical", 123, True],
)
def test_internal_search_and_answer_reject_invalid_mode(invalid_mode):
    repository = FakeRepository()
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    )

    search_resp = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "mode": invalid_mode,
        },
    )
    answer_resp = client.post(
        "/internal/answer",
        json=answer_body(mode=invalid_mode),
    )

    assert search_resp.status_code == 400
    assert search_resp.json() == {"error": "bad_request"}
    assert answer_resp.status_code == 400
    assert answer_resp.json() == {"error": "bad_request"}
    assert repository.search_calls == []
    assert repository.hybrid_calls == []


def test_internal_search_and_answer_accept_rerank_omitted_null_false_true():
    rerank_settings = replace(
        ANSWER_SETTINGS,
        rerank=RerankConfig(model_name="cross-encoder/ms-marco-MiniLM-L-6-v2", max_candidates=40),
    )
    for raw_rerank, expect_rerank in (
        ("omitted", False),
        (None, False),
        (False, False),
        (True, True),
    ):
        repository = FakeRepository()
        reranker = FakeReranker(scores=(0.95,))
        client = client_for(
            repository=repository,
            chat_provider=FakeChatProvider(response="respuesta [1]"),
            settings=rerank_settings,
            reranker=reranker,
        )
        search_payload = {"tenant_id": str(TENANT_ID), "query": "consulta", "limit": 5}
        answer_payload = answer_body()
        if raw_rerank != "omitted":
            search_payload["rerank"] = raw_rerank
            answer_payload["rerank"] = raw_rerank

        search_resp = client.post("/internal/search", json=search_payload)
        answer_resp = client.post("/internal/answer", json=answer_payload)

        assert search_resp.status_code == 200
        assert answer_resp.status_code == 200
        if expect_rerank:
            assert len(reranker.calls) == 2
            assert search_resp.json()["results"][0]["score"] == 0.95
            assert answer_resp.json()["citations"][0]["score"] == 0.95
            assert repository.search_calls[0][2] == 20
        else:
            assert reranker.calls == []
            assert repository.search_calls[0][2] == 5


@pytest.mark.parametrize("invalid_rerank", ["true", "false", 1, 0, [], {}])
def test_internal_search_and_answer_reject_invalid_rerank(invalid_rerank):
    reranker = FakeReranker()
    client = client_for(
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
        reranker=reranker,
    )

    search_resp = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "rerank": invalid_rerank,
        },
    )
    answer_resp = client.post(
        "/internal/answer",
        json=answer_body(rerank=invalid_rerank),
    )

    assert search_resp.status_code == 400
    assert search_resp.json() == {"error": "bad_request"}
    assert answer_resp.status_code == 400
    assert answer_resp.json() == {"error": "bad_request"}
    assert reranker.calls == []


def test_rerank_true_without_configured_reranker_returns_503_while_default_and_readyz_succeed():
    client = client_for(
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
        reranker=None,
    )

    search_rerank = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta", "rerank": True},
    )
    answer_rerank = client.post(
        "/internal/answer",
        json=answer_body(rerank=True),
    )
    search_default = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta"},
    )
    search_false = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta", "rerank": False},
    )
    ready_resp = client.get("/readyz")

    assert search_rerank.status_code == 503
    assert search_rerank.json() == {"error": "service_unavailable"}
    assert answer_rerank.status_code == 503
    assert answer_rerank.json() == {"error": "service_unavailable"}
    assert search_default.status_code == 200
    assert search_false.status_code == 200
    assert ready_resp.status_code == 200
    assert ready_resp.json() == {"status": "ready"}


def _parse_sse_body(text):
    events = []
    for block in text.strip().split("\n\n"):
        if not block:
            continue
        lines = block.split("\n")
        assert len(lines) == 2
        assert lines[0].startswith("event: ")
        assert lines[1].startswith("data: ")
        events.append((lines[0][7:], json.loads(lines[1][6:])))
    return events


def test_internal_answer_stream_true_returns_sse_events():
    client = client_for(
        chat_provider=FakeChatProvider(stream_chunks=("hola ", "mundo [1]")),
        settings=ANSWER_SETTINGS,
    )

    response = client.post(
        "/internal/answer",
        headers={"X-Request-ID": "req-stream-123"},
        json=answer_body(stream=True),
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"
    assert response.headers["x-request-id"] == "req-stream-123"
    assert _parse_sse_body(response.text) == [
        ("delta", {"delta": "hola "}),
        ("delta", {"delta": "mundo [1]"}),
        (
            "done",
            {
                "answer": "hola mundo [1]",
                "citations": [
                    {
                        "id": 1,
                        "document_id": str(RESULT.document_id),
                        "filename": "manual.pdf",
                        "chunk_index": 2,
                        "page_start": 3,
                        "page_end": 4,
                        "content": "texto del chunk",
                        "score": 0.82,
                    }
                ],
            },
        ),
    ]


@pytest.mark.parametrize("stream_value", ["omitted", False, None])
def test_internal_answer_stream_false_or_null_returns_json(stream_value):
    client = client_for(
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
    )
    payload = answer_body()
    if stream_value != "omitted":
        payload["stream"] = stream_value

    response = client.post("/internal/answer", json=payload)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["answer"] == "respuesta [1]"


@pytest.mark.parametrize("invalid_stream", ["true", 1])
def test_internal_answer_rejects_non_boolean_stream(invalid_stream):
    client = client_for(
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    )

    response = client.post(
        "/internal/answer",
        json=answer_body(stream=invalid_stream),
    )

    assert response.status_code == 400
    assert response.json() == {"error": "bad_request"}


def test_internal_answer_stream_pre_stream_errors_return_json():
    inactive_resp = client_for(
        repository=FakeRepository(active=False),
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body(stream=True))
    llm_error_resp = client_for(
        chat_provider=FakeChatProvider(error=LLMProviderError("down")),
        settings=ANSWER_SETTINGS,
    ).post("/internal/answer", json=answer_body(stream=True))
    unconfigured_resp = client_for(
        chat_provider=None,
        settings=SETTINGS,
    ).post("/internal/answer", json=answer_body(stream=True))

    assert inactive_resp.status_code == 404
    assert inactive_resp.json() == {"error": "tenant_inactive"}
    assert llm_error_resp.status_code == 503
    assert llm_error_resp.json() == {"error": "service_unavailable"}
    assert unconfigured_resp.status_code == 503
    assert unconfigured_resp.json() == {"error": "service_unavailable"}


def test_internal_search_rejects_stream_field():
    client = client_for(
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    )

    response = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta", "stream": True},
    )

    assert response.status_code == 400
    assert response.json() == {"error": "bad_request"}


def test_internal_search_and_answer_accept_metadata_filter_and_null():
    repository = FakeRepository()
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(stream_chunks=("respuesta [1]",)),
        settings=ANSWER_SETTINGS,
    )
    metadata_filter = {"department": "legal", "year": 2026, "ratio": 0.5, "active": True}

    search_resp = client.post(
        "/internal/search",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "metadata_filter": metadata_filter,
        },
    )
    answer_resp = client.post(
        "/internal/answer",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "metadata_filter": metadata_filter,
        },
    )
    stream_resp = client.post(
        "/internal/answer",
        json={
            "tenant_id": str(TENANT_ID),
            "query": "consulta",
            "metadata_filter": metadata_filter,
            "stream": True,
        },
    )
    null_resp = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta", "metadata_filter": None},
    )

    assert search_resp.status_code == 200
    assert answer_resp.status_code == 200
    assert stream_resp.status_code == 200
    assert null_resp.status_code == 200
    assert repository.search_calls[0][7] == metadata_filter
    assert repository.search_calls[1][7] == metadata_filter
    assert repository.search_calls[2][7] == metadata_filter
    assert repository.search_calls[3][7] is None


@pytest.mark.parametrize(
    "invalid_filter",
    [
        {},
        "legal",
        ["legal"],
        {f"k_{i}": i for i in range(21)},
        {"": "v"},
        {"bad key": "v"},
        {"a" * 65: "v"},
        {"k": "a" * 257},
        {"k": {"nested": 1}},
        {"k": ["a"]},
        {"k": None},
        {f"key_{i:02d}": "a" * 256 for i in range(18)},
    ],
)
def test_internal_endpoints_reject_invalid_metadata_filter(invalid_filter):
    client = client_for(
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    )

    for path in ("/internal/search", "/internal/answer"):
        resp = client.post(
            path,
            json={
                "tenant_id": str(TENANT_ID),
                "query": "consulta",
                "metadata_filter": invalid_filter,
            },
        )
        assert resp.status_code == 400
        assert resp.json() == {"error": "bad_request"}


def test_internal_endpoints_reject_non_finite_metadata_filter():
    client = client_for(
        chat_provider=FakeChatProvider(),
        settings=ANSWER_SETTINGS,
    )
    for bad_json in (
        '{"tenant_id":"' + str(TENANT_ID) + '","query":"consulta","metadata_filter":{"x":NaN}}',
        '{"tenant_id":"' + str(TENANT_ID) + '","query":"consulta","metadata_filter":{"x":Infinity}}',
    ):
        resp = client.post(
            "/internal/search",
            content=bad_json,
            headers={"Content-Type": "application/json"},
        )
        assert resp.status_code == 400
        assert resp.json() == {"error": "bad_request"}


@pytest.mark.parametrize(
    ("path", "extra"),
    [
        ("/internal/search", {"mode": None, "rerank": None}),
        ("/internal/answer", {"mode": None, "rerank": None, "stream": None}),
    ],
)
def test_null_mode_rerank_and_stream_use_defaults(path, extra, monkeypatch):
    from app.api import AnswerRequest, SearchRequest

    captured = []
    orig_to_query = SearchRequest.to_search_query if path == "/internal/search" else AnswerRequest.to_search_query

    def spy_to_query(self):
        query = orig_to_query(self)
        captured.append(query)
        return query

    target_cls = SearchRequest if path == "/internal/search" else AnswerRequest
    monkeypatch.setattr(target_cls, "to_search_query", spy_to_query)

    client = client_for(
        chat_provider=FakeChatProvider(response="respuesta [1]"),
        settings=ANSWER_SETTINGS,
    )
    resp = client.post(
        path,
        json={"tenant_id": str(TENANT_ID), "query": "consulta", **extra},
    )

    assert resp.status_code == 200
    assert len(captured) == 1
    assert captured[0].mode == "semantic"
    assert captured[0].rerank is False


def test_context_assembly_applies_only_to_answer_and_never_alters_search():
    doc_id = RESULT.document_id
    dup_doc_id = uuid4()
    seed = replace(
        RESULT,
        chunk_index=1,
        page_start=2,
        page_end=2,
        content="[Context: Guia]\n\nCentro de la guia.",
        score=0.90,
    )
    duplicate = SearchResult(
        document_id=dup_doc_id,
        filename="copia.pdf",
        chunk_index=0,
        page_start=1,
        page_end=1,
        content="[Context: Copia]\n\ncentro de la guia.",
        score=0.70,
    )
    neighbors = (
        ChunkRecord(
            document_id=doc_id,
            chunk_index=0,
            page_start=1,
            page_end=1,
            content="# Guia\n\nInicio.",
        ),
        ChunkRecord(
            document_id=doc_id,
            chunk_index=2,
            page_start=3,
            page_end=3,
            content="[Context: Guia]\n\nFinal.",
        ),
    )
    settings = replace(
        ANSWER_SETTINGS,
        answer_context=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
    )
    repository = FakeRepository(
        results=(seed, duplicate),
        neighbor_records=neighbors,
    )
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(
            response="ok [1]", stream_chunks=("ok ", "[1]")
        ),
        settings=settings,
    )

    search_resp = client.post(
        "/internal/search",
        json={"tenant_id": str(TENANT_ID), "query": "consulta", "limit": 5},
    )
    assert search_resp.status_code == 200
    assert len(search_resp.json()["results"]) == 2
    assert search_resp.json()["results"][0]["content"] == seed.content
    assert repository.neighbor_calls == []

    answer_resp = client.post("/internal/answer", json=answer_body())
    assert answer_resp.status_code == 200
    sync_citation = answer_resp.json()["citations"][0]
    assert sync_citation["page_start"] == 1
    assert sync_citation["page_end"] == 3
    assert "# Guia" in sync_citation["content"]
    assert "Final." in sync_citation["content"]
    assert len(repository.neighbor_calls) == 1

    stream_resp = client.post("/internal/answer", json=answer_body(stream=True))
    assert stream_resp.status_code == 200
    done_event, done_payload = _parse_sse_body(stream_resp.text)[-1]
    assert done_event == "done"
    assert done_payload["citations"] == [sync_citation]
    assert len(repository.neighbor_calls) == 2


def test_neighbor_fetch_failure_returns_503_json_pre_stream():
    settings = replace(
        ANSWER_SETTINGS,
        answer_context=AnswerContextConfig(neighbor_window=1, max_context_chars=16_000),
    )
    repository = FakeRepository(
        neighbor_error=psycopg_pool.PoolTimeout("neighbor pool secret")
    )
    client = client_for(
        repository=repository,
        chat_provider=FakeChatProvider(),
        settings=settings,
    )

    resp = client.post("/internal/answer", json=answer_body(stream=True))

    assert resp.status_code == 503
    assert resp.headers["content-type"].startswith("application/json")
    assert resp.json() == {"error": "service_unavailable"}
    assert "neighbor pool secret" not in resp.text
