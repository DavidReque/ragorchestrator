from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient

from app.config import EmbeddingConfig, Settings
from app.provider import QueryTooLongError
from app.repository import SearchResult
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
    content="texto del chunk",
    score=0.82,
)
DEFAULT_PROVIDER = object()


class FakeRepository:
    def __init__(self, *, active=True, ping_error=None, search_error=None):
        self.active = active
        self.ping_error = ping_error
        self.search_error = search_error
        self.search_calls = []

    def tenant_is_active(self, tenant_id):
        return self.active

    def search(self, tenant_id, vector, limit, model_name, embedder_version):
        self.search_calls.append(
            (tenant_id, vector, limit, model_name, embedder_version)
        )
        if self.search_error is not None:
            raise self.search_error
        return (RESULT,)

    def ping(self):
        if self.ping_error is not None:
            raise self.ping_error


class FakeProvider:
    def __init__(self, *, error=None):
        self.error = error
        self.queries = []

    def embed_query(self, query):
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return (0.25,) * 384


def client_for(repository=None, provider=DEFAULT_PROVIDER):
    repository = repository or FakeRepository()
    if provider is DEFAULT_PROVIDER:
        provider = FakeProvider()
    return TestClient(create_app(SETTINGS, repository, provider))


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
