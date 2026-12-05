from uuid import UUID

from .config import EmbeddingConfig
from .provider import QueryEmbeddingProvider
from .repository import SearchRepository, SearchResult


class TenantInactiveError(Exception):
    pass


class SearchService:
    def __init__(
        self,
        repository: SearchRepository,
        provider: QueryEmbeddingProvider,
        embedding: EmbeddingConfig,
    ) -> None:
        self._repository = repository
        self._provider = provider
        self._embedding = embedding

    def search(
        self,
        tenant_id: UUID,
        query: str,
        limit: int,
        document_ids: tuple[UUID, ...] | None = None,
        min_score: float | None = None,
        mode: str = "semantic",
    ) -> tuple[SearchResult, ...]:
        if not self._repository.tenant_is_active(tenant_id):
            raise TenantInactiveError("tenant is inactive or missing")
        vector = self._provider.embed_query(query)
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
            )
        return self._repository.search(
            tenant_id,
            vector,
            limit,
            self._embedding.model_name,
            self._embedding.version,
            document_ids,
            min_score,
        )
