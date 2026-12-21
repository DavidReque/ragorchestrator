from uuid import uuid4

import pytest

from app.config import EmbeddingConfig
from app.metrics import SearchMetrics
from app.provider import ProviderError, QueryTooLongError
from app.repository import SearchResult
from app.reranker import RerankerError, RerankerUnavailableError
from app.service import SearchQuery, SearchService, TenantInactiveError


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
        metadata_filter=None,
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
                metadata_filter,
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
        metadata_filter=None,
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
                metadata_filter,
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


def sample_result(**overrides):
    values = dict(
        document_id=uuid4(),
        filename="manual.pdf",
        chunk_index=0,
        page_start=1,
        page_end=2,
        content="contenido",
        score=0.9,
    )
    values.update(overrides)
    return SearchResult(**values)


class FakeReranker:
    def __init__(self, scores=(), error=None, events=None):
        self.scores = tuple(scores)
        self.error = error
        self.events = events if events is not None else []
        self.calls = []

    def score(self, query, documents):
        self.events.append("rerank")
        self.calls.append((query, tuple(documents)))
        if self.error is not None:
            raise self.error
        return self.scores


def test_inactive_tenant_is_rejected_before_embedding_or_searching():
    events = []
    repository = FakeRepository(active=False, events=events)
    provider = FakeProvider(events=events)
    service = SearchService(repository, provider, CONFIG)

    with pytest.raises(TenantInactiveError):
        service.search(SearchQuery(tenant_id=uuid4(), query="consulta", limit=10))

    assert provider.queries == []
    assert repository.search_calls == []
    assert events == ["tenant_is_active"]


def test_query_too_long_does_not_reach_repository():
    repository = FakeRepository()
    provider = FakeProvider(error=QueryTooLongError("too long"))
    service = SearchService(repository, provider, CONFIG)

    with pytest.raises(QueryTooLongError):
        service.search(
            SearchQuery(tenant_id=uuid4(), query="consulta muy larga", limit=10)
        )

    assert repository.search_calls == []


def test_valid_query_is_embedded_before_searching_with_configured_model():
    events = []
    tenant_id = uuid4()
    vector = (0.25,) * 384
    repository = FakeRepository(results=(sample_result(),), events=events)
    provider = FakeProvider(vector=vector, events=events)
    service = SearchService(repository, provider, CONFIG)

    results = service.search(
        SearchQuery(tenant_id=tenant_id, query="como se procesa", limit=5)
    )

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

    service.search(
        SearchQuery(
            tenant_id=tenant_id,
            query="como se procesa",
            limit=5,
            document_ids=doc_ids,
        )
    )

    assert repository.search_calls == [
        (
            tenant_id,
            vector,
            5,
            "sentence-transformers/all-MiniLM-L6-v2",
            "sentence-transformers-v1",
            doc_ids,
            None,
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

    service.search(
        SearchQuery(
            tenant_id=tenant_id,
            query="como se procesa",
            limit=5,
            document_ids=doc_ids,
            min_score=0.75,
        )
    )

    assert repository.search_calls == [
        (
            tenant_id,
            vector,
            5,
            "sentence-transformers/all-MiniLM-L6-v2",
            "sentence-transformers-v1",
            doc_ids,
            0.75,
            None,
        )
    ]


def test_empty_result_is_returned_as_empty_tuple():
    repository = FakeRepository(results=())
    service = SearchService(repository, FakeProvider(), CONFIG)

    assert (
        service.search(SearchQuery(tenant_id=uuid4(), query="consulta", limit=10))
        == ()
    )


def test_provider_failure_propagates_with_its_type():
    repository = FakeRepository()
    provider = FakeProvider(error=ProviderError("model unavailable"))
    service = SearchService(repository, provider, CONFIG)

    with pytest.raises(ProviderError):
        service.search(SearchQuery(tenant_id=uuid4(), query="consulta", limit=10))

    assert repository.search_calls == []


def test_repository_failure_propagates():
    repository = FakeRepository(error=RuntimeError("database down"))
    service = SearchService(repository, FakeProvider(), CONFIG)

    with pytest.raises(RuntimeError, match="database down"):
        service.search(SearchQuery(tenant_id=uuid4(), query="consulta", limit=10))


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
        SearchQuery(
            tenant_id=tenant_id,
            query="error E-402",
            limit=5,
            document_ids=doc_ids,
            min_score=0.4,
            mode="hybrid",
        )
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
            None,
        )
    ]


def test_search_service_defaults_to_semantic_search():
    repository = FakeRepository(results=(sample_result(),))
    service = SearchService(repository, FakeProvider(), CONFIG)

    service.search(
        SearchQuery(
            tenant_id=uuid4(), query="consulta", limit=5, mode="semantic"
        )
    )

    assert len(repository.search_calls) == 1
    assert repository.hybrid_calls == []


def test_rerank_without_configured_reranker_raises_unavailable_before_repo_or_embed():
    events = []
    repository = FakeRepository(events=events)
    provider = FakeProvider(events=events)
    service = SearchService(repository, provider, CONFIG, reranker=None)

    with pytest.raises(RerankerUnavailableError):
        service.search(
            SearchQuery(tenant_id=uuid4(), query="consulta", limit=5, rerank=True)
        )

    assert events == []
    assert provider.queries == []
    assert repository.search_calls == []


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
def test_rerank_expands_candidates_reorders_breaks_ties_slices_and_filters_min_score(mode):
    events = []
    tenant_id = uuid4()
    doc_ids = (uuid4(),)
    vector = (0.25,) * 384
    # First-stage scores are all below min_score=0.75, ensuring min_score runs post-rerank.
    c0 = sample_result(chunk_index=0, content="chunk zero", score=0.20)
    c1 = sample_result(chunk_index=1, content="chunk one", score=0.15)
    c2 = sample_result(chunk_index=2, content="chunk two", score=0.10)
    c3 = sample_result(chunk_index=3, content="chunk three", score=0.05)

    repository = FakeRepository(results=(c0, c1, c2, c3), events=events)
    provider = FakeProvider(vector=vector, events=events)
    reranker = FakeReranker(scores=(0.80, 0.90, 0.90, 0.60), events=events)
    metrics = SearchMetrics()
    service = SearchService(
        repository,
        provider,
        CONFIG,
        reranker=reranker,
        rerank_max_candidates=30,
        metrics=metrics,
    )

    results = service.search(
        SearchQuery(
            tenant_id=tenant_id,
            query="consulta rerank",
            limit=2,
            document_ids=doc_ids,
            min_score=0.75,
            mode=mode,
            rerank=True,
        )
    )

    # limit=2 -> max(2, min(max(2*4, 20), 30)) = 20, with min_score=None in stage 1
    if mode == "hybrid":
        assert repository.hybrid_calls == [
            (
                tenant_id,
                "consulta rerank",
                vector,
                20,
                "sentence-transformers/all-MiniLM-L6-v2",
                "sentence-transformers-v1",
                doc_ids,
                None,
                None,
            )
        ]
    else:
        assert repository.search_calls == [
            (
                tenant_id,
                vector,
                20,
                "sentence-transformers/all-MiniLM-L6-v2",
                "sentence-transformers-v1",
                doc_ids,
                None,
                None,
            )
        ]

    assert reranker.calls == [
        ("consulta rerank", ("chunk zero", "chunk one", "chunk two", "chunk three"))
    ]
    # c1 and c2 tied at 0.90 -> original_index breaks tie (c1 before c2); c0 (0.80) sliced out by limit=2.
    assert [(r.chunk_index, r.score) for r in results] == [(1, 0.90), (2, 0.90)]
    rendered = metrics.render()
    assert 'rag_search_rerank_requests_total{outcome="ok"} 1' in rendered
    assert "rag_search_rerank_duration_seconds_count 1" in rendered


def test_rerank_with_min_score_filters_low_reranked_scores_after_slicing():
    c0 = sample_result(chunk_index=0, content="low", score=0.95)
    c1 = sample_result(chunk_index=1, content="high", score=0.10)
    repository = FakeRepository(results=(c0, c1))
    reranker = FakeReranker(scores=(0.40, 0.85))
    service = SearchService(repository, FakeProvider(), CONFIG, reranker=reranker)

    results = service.search(
        SearchQuery(
            tenant_id=uuid4(),
            query="consulta",
            limit=2,
            min_score=0.75,
            rerank=True,
        )
    )

    assert [(r.chunk_index, r.score) for r in results] == [(1, 0.85)]


def test_rerank_empty_candidates_skips_reranker_and_metrics():
    repository = FakeRepository(results=())
    reranker = FakeReranker()
    metrics = SearchMetrics()
    service = SearchService(
        repository, FakeProvider(), CONFIG, reranker=reranker, metrics=metrics
    )

    results = service.search(
        SearchQuery(tenant_id=uuid4(), query="consulta", limit=5, rerank=True)
    )

    assert results == ()
    assert reranker.calls == []
    assert "rag_search_rerank_duration_seconds_count 0" in metrics.render()


def test_rerank_error_records_metric_and_propagates():
    repository = FakeRepository(results=(sample_result(),))
    reranker = FakeReranker(error=RerankerError("rerank failed"))
    metrics = SearchMetrics()
    service = SearchService(
        repository, FakeProvider(), CONFIG, reranker=reranker, metrics=metrics
    )

    with pytest.raises(RerankerError, match="rerank failed"):
        service.search(
            SearchQuery(tenant_id=uuid4(), query="consulta", limit=5, rerank=True)
        )

    rendered = metrics.render()
    assert 'rag_search_rerank_requests_total{outcome="error"} 1' in rendered
    assert "rag_search_rerank_duration_seconds_count 1" in rendered


@pytest.mark.parametrize("mode", ["semantic", "hybrid"])
@pytest.mark.parametrize("rerank", [False, True])
def test_search_forwards_metadata_filter_in_semantic_hybrid_and_rerank(mode, rerank):
    tenant_id = uuid4()
    metadata_filter = {"department": "legal", "year": 2026}
    repository = FakeRepository(results=(sample_result(),))
    reranker = FakeReranker(scores=(0.9,)) if rerank else None
    service = SearchService(repository, FakeProvider(), CONFIG, reranker=reranker)

    service.search(
        SearchQuery(
            tenant_id=tenant_id,
            query="consulta",
            limit=5,
            mode=mode,
            rerank=rerank,
            metadata_filter=metadata_filter,
        )
    )

    calls = repository.hybrid_calls if mode == "hybrid" else repository.search_calls
    assert len(calls) == 1
    assert calls[0][-1] == metadata_filter


def test_rerank_without_reranker_raises_unavailable():
    service = SearchService(FakeRepository(), FakeProvider(), CONFIG, reranker=None)

    with pytest.raises(RerankerUnavailableError, match="reranker is not configured"):
        service._rerank("consulta", (sample_result(),), limit=5, min_score=None)
