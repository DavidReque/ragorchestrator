from uuid import uuid4

import pytest

from app.config import EmbeddingConfig
from app.provider import ProviderError, QueryTooLongError
from app.repository import SearchResult
from app.service import SearchService, TenantInactiveError


CONFIG = EmbeddingConfig(
    model_name="sentence-transformers/all-MiniLM-L6-v2",
    dimensions=384,
    version="sentence-transformers-v1",
)


class FakeRepository:
    def __init__(self, *, active=True, results=(), error=None, events=None):
        self.active = active
        self.results = results
        self.error = error
        self.events = events if events is not None else []
        self.search_calls = []
        self.hybrid_calls = []

    def tenant_is_active(self, tenant_id):
        self.events.append("tenant_is_active")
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
    ):
        self.events.append("search")
        self.search_calls.append(
            (
                tenant_id,
                vector,
                limit,
                model_name,
                embedder_version,
                document_ids,
                min_score,
            )
        )
        if self.error is not None:
            raise self.error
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
    ):
        self.events.append("search_hybrid")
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
            )
        )
        if self.error is not None:
            raise self.error
        return self.results


class FakeProvider:
    def __init__(self, *, vector=(0.5,) * 384, error=None, events=None):
        self.vector = vector
        self.error = error
        self.events = events if events is not None else []
        self.queries = []

    def embed_query(self, query):
        self.events.append("embed_query")
        self.queries.append(query)
        if self.error is not None:
            raise self.error
        return self.vector


def sample_result():
    return SearchResult(
        document_id=uuid4(),
        filename="manual.pdf",
        chunk_index=0,
        page_start=1,
        page_end=2,
        content="contenido",
        score=0.9,
    )


def test_inactive_tenant_is_rejected_before_embedding_or_searching():
    events = []
    repository = FakeRepository(active=False, events=events)
    provider = FakeProvider(events=events)
    service = SearchService(repository, provider, CONFIG)

    with pytest.raises(TenantInactiveError):
        service.search(uuid4(), "consulta", 10)

    assert provider.queries == []
    assert repository.search_calls == []
    assert events == ["tenant_is_active"]


def test_query_too_long_does_not_reach_repository():
    repository = FakeRepository()
    provider = FakeProvider(error=QueryTooLongError("too long"))
    service = SearchService(repository, provider, CONFIG)

    with pytest.raises(QueryTooLongError):
        service.search(uuid4(), "consulta muy larga", 10)

    assert repository.search_calls == []


def test_valid_query_is_embedded_before_searching_with_configured_model():
    events = []
    tenant_id = uuid4()
    vector = (0.25,) * 384
    repository = FakeRepository(results=(sample_result(),), events=events)
    provider = FakeProvider(vector=vector, events=events)
    service = SearchService(repository, provider, CONFIG)

    results = service.search(tenant_id, "como se procesa", 5)

    assert events == ["tenant_is_active", "embed_query", "search"]
    assert provider.queries == ["como se procesa"]
    assert repository.search_calls == [
        (
            tenant_id,
            vector,
            5,
            "sentence-transformers/all-MiniLM-L6-v2",
            "sentence-transformers-v1",
            None,
            None,
        )
    ]
    assert results == repository.results


def test_search_forwards_document_ids_to_repository():
    tenant_id = uuid4()
    doc_ids = (uuid4(), uuid4())
    vector = (0.25,) * 384
    repository = FakeRepository(results=(sample_result(),))
    provider = FakeProvider(vector=vector)
    service = SearchService(repository, provider, CONFIG)

    service.search(tenant_id, "como se procesa", 5, doc_ids)

    assert repository.search_calls == [
        (
            tenant_id,
            vector,
            5,
            "sentence-transformers/all-MiniLM-L6-v2",
            "sentence-transformers-v1",
            doc_ids,
            None,
        )
    ]


def test_search_forwards_min_score_to_repository():
    tenant_id = uuid4()
    doc_ids = (uuid4(),)
    vector = (0.25,) * 384
    repository = FakeRepository(results=(sample_result(),))
    provider = FakeProvider(vector=vector)
    service = SearchService(repository, provider, CONFIG)

    service.search(tenant_id, "como se procesa", 5, doc_ids, 0.75)

    assert repository.search_calls == [
        (
            tenant_id,
            vector,
            5,
            "sentence-transformers/all-MiniLM-L6-v2",
            "sentence-transformers-v1",
            doc_ids,
            0.75,
        )
    ]


def test_empty_result_is_returned_as_empty_tuple():
    repository = FakeRepository(results=())
    service = SearchService(repository, FakeProvider(), CONFIG)

    assert service.search(uuid4(), "consulta", 10) == ()


def test_provider_failure_propagates_with_its_type():
    repository = FakeRepository()
    provider = FakeProvider(error=ProviderError("model unavailable"))
    service = SearchService(repository, provider, CONFIG)

    with pytest.raises(ProviderError):
        service.search(uuid4(), "consulta", 10)

    assert repository.search_calls == []


def test_repository_failure_propagates():
    repository = FakeRepository(error=RuntimeError("database down"))
    service = SearchService(repository, FakeProvider(), CONFIG)

    with pytest.raises(RuntimeError, match="database down"):
        service.search(uuid4(), "consulta", 10)


def test_search_service_routes_hybrid_mode_to_search_hybrid():
    events = []
    tenant_id = uuid4()
    doc_ids = (uuid4(),)
    vector = (0.25,) * 384
    expected = (sample_result(),)
    repository = FakeRepository(results=expected, events=events)
    provider = FakeProvider(vector=vector, events=events)
    service = SearchService(repository, provider, CONFIG)

    results = service.search(
        tenant_id, "error E-402", 5, doc_ids, 0.4, mode="hybrid"
    )

    assert results == expected
    assert events == ["tenant_is_active", "embed_query", "search_hybrid"]
    assert repository.search_calls == []
    assert repository.hybrid_calls == [
        (
            tenant_id,
            "error E-402",
            vector,
            5,
            "sentence-transformers/all-MiniLM-L6-v2",
            "sentence-transformers-v1",
            doc_ids,
            0.4,
        )
    ]


def test_search_service_defaults_to_semantic_search():
    repository = FakeRepository(results=(sample_result(),))
    service = SearchService(repository, FakeProvider(), CONFIG)

    service.search(uuid4(), "consulta", 5, mode="semantic")

    assert len(repository.search_calls) == 1
    assert repository.hybrid_calls == []
