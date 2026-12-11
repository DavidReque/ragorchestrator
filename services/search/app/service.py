from dataclasses import replace
import time
from typing import Any
from uuid import UUID

from .config import DEFAULT_RERANK_MAX_CANDIDATES, EmbeddingConfig
from .metrics import SearchMetrics
from .provider import QueryEmbeddingProvider
from .repository import SearchRepository, SearchResult, _filter_min_score
from .reranker import RerankerProvider, RerankerUnavailableError


RERANK_MIN_CANDIDATES = 20
RERANK_CANDIDATE_MULTIPLIER = 4


class TenantInactiveError(Exception):
    pass


def _rerank_candidate_limit(limit: int, max_candidates: int) -> int:
    return max(
        limit,
        min(max(limit * RERANK_CANDIDATE_MULTIPLIER, RERANK_MIN_CANDIDATES), max_candidates),
    )


class SearchService:
    def __init__(
        self,
        repository: SearchRepository,
        provider: QueryEmbeddingProvider,
        embedding: EmbeddingConfig,
        reranker: RerankerProvider | None = None,
        rerank_max_candidates: int = DEFAULT_RERANK_MAX_CANDIDATES,
        metrics: SearchMetrics | None = None,
    ) -> None:
        self._repository = repository
        self._provider = provider
        self._embedding = embedding
        self._reranker = reranker
        self._rerank_max_candidates = rerank_max_candidates
        self._metrics = metrics

    def search(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        document_ids: tuple[UUID, ...] | None = None,
        min_score: float | None = None,
        mode: str = "semantic",
        rerank: bool = False,
        metadata_filter: dict[str, Any] | None = None,
    ) -> tuple[SearchResult, ...]:
        if rerank and self._reranker is None:
            raise RerankerUnavailableError("reranker is not configured")
        if not self._repository.tenant_is_active(tenant_id):
            raise TenantInactiveError("tenant is inactive or missing")
        vector = self._provider.embed_query(query)
        if not rerank:
            return self._retrieve(
                tenant_id,
                query,
                vector,
                limit,
                document_ids,
                min_score,
                mode,
                metadata_filter,
            )
        candidate_limit = _rerank_candidate_limit(limit, self._rerank_max_candidates)
        # Defer min_score until after reranking because cross-encoder scores replace stage-1 scores.
        candidates = self._retrieve(
            tenant_id,
            query,
            vector,
            candidate_limit,
            document_ids,
            None,
            mode,
            metadata_filter,
        )
        return self._rerank(query, candidates, limit, min_score)

    def _retrieve(
        self,
        tenant_id: UUID,
        query: str,
        vector: tuple[float, ...],
        limit: int,
        document_ids: tuple[UUID, ...] | None,
        min_score: float | None,
        mode: str,
        metadata_filter: dict[str, Any] | None,
    ) -> tuple[SearchResult, ...]:
        if mode == "hybrid":
            return self._repository.search_hybrid(
                tenant_id,
                query,
                vector,
                limit,
                self._embedding.model_name,
                self._embedding.version,
                document_ids,
                min_score,
                metadata_filter,
            )
        return self._repository.search(
            tenant_id,
            vector,
            limit,
            self._embedding.model_name,
            self._embedding.version,
            document_ids,
            min_score,
            metadata_filter,
        )

    def _rerank(
        self,
        query: str,
        candidates: tuple[SearchResult, ...],
        limit: int,
        min_score: float | None,
    ) -> tuple[SearchResult, ...]:
        if not candidates:
            return ()
        assert self._reranker is not None
        started = time.perf_counter()
        try:
            scores = self._reranker.score(
                query, tuple(candidate.content for candidate in candidates)
            )
        except Exception:
            if self._metrics is not None:
                self._metrics.observe_rerank_request(
                    "error", time.perf_counter() - started
                )
            raise
        if self._metrics is not None:
            self._metrics.observe_rerank_request("ok", time.perf_counter() - started)

        ranked = sorted(
            enumerate(zip(candidates, scores, strict=True)),
            key=lambda item: (-item[1][1], item[0]),
        )
        reranked = tuple(
            replace(candidate, score=score)
            for _, (candidate, score) in ranked[:limit]
        )
        return _filter_min_score(reranked, min_score)
