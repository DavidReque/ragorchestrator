from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from itertools import product
import json
from typing import Any
from uuid import UUID

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector
from psycopg_pool import ConnectionPool

from .config import Settings


@dataclass(frozen=True)
class SearchResult:
    document_id: UUID
    filename: str # Original filename of the document
    chunk_index: int # Index of the chunk within the document
    page_start: int # Starting page number of the chunk
    page_end: int # Ending page number of the chunk
    content: str # Text content of the chunk
    score: float # Similarity score between the query vector and the chunk's embedding


@dataclass(frozen=True)
class ChunkRecord:
    document_id: UUID
    chunk_index: int
    page_start: int
    page_end: int
    content: str
    unit_type: str | None = None


RRF_K = 60 # Reciprocal Rank Fusion parameter for combining search results
HYBRID_MIN_CANDIDATES = 20 # Minimum number of candidates to consider for hybrid search
HYBRID_MAX_CANDIDATES = 100 # Maximum number of candidates to consider for hybrid search
HYBRID_CANDIDATE_MULTIPLIER = 4 # Multiplier for determining candidate limit in hybrid search


def _build_chunk_query_sql(
    score_expr: str,
    order_by: str,
    *,
    extra_where: str = "",
    filter_by_documents: bool = False,
    filter_by_metadata: bool = False,
) -> str:
    document_filter = (
        "  AND d.id = ANY(%(document_ids)s)\n" if filter_by_documents else ""
    )
    metadata_filter = (
        "  AND d.metadata @> %(metadata_filter)s::jsonb\n"
        if filter_by_metadata
        else ""
    )
    return f"""
SELECT
    d.id,
    d.original_filename,
    c.chunk_index,
    c.page_start,
    c.page_end,
    c.text_content,
    {score_expr} AS score
FROM document_embeddings AS e
JOIN document_chunks AS c
  ON c.document_id = e.document_id
 AND c.chunk_index = e.chunk_index
JOIN documents AS d
  ON d.id = c.document_id
JOIN tenants AS tn
  ON tn.id = d.tenant_id
WHERE d.tenant_id = %(tenant_id)s
{document_filter}{metadata_filter}  AND tn.is_active
  AND d.status = 'completed'
  AND e.model_name = %(model_name)s
  AND e.embedder_version = %(embedder_version)s
{extra_where}  AND EXISTS (
      SELECT 1
      FROM tasks AS t
      WHERE t.document_id = d.id
        AND t.tenant_id = d.tenant_id
        AND t.task_type = 'document.embed'
        AND t.status = 'completed'
  )
ORDER BY {order_by}
LIMIT %(limit)s
"""


def _build_search_sql(
    *, filter_by_documents: bool, filter_by_metadata: bool = False
) -> str:
    return _build_chunk_query_sql(
        "1 - (e.embedding <=> %(query_vector)s)",
        "e.embedding <=> %(query_vector)s",
        filter_by_documents=filter_by_documents,
        filter_by_metadata=filter_by_metadata,
    )


def _build_lexical_search_sql(
    *, filter_by_documents: bool, filter_by_metadata: bool = False
) -> str:
    ts_query = "websearch_to_tsquery('simple', %(query_text)s)"
    return _build_chunk_query_sql(
        f"ts_rank_cd(c.search_vector, {ts_query})",
        "score DESC, d.id, c.chunk_index",
        extra_where=f"  AND c.search_vector @@ {ts_query}\n",
        filter_by_documents=filter_by_documents,
        filter_by_metadata=filter_by_metadata,
    )


_SEARCH_SQL_BY_FILTERS = {
    (filter_by_documents, filter_by_metadata): _build_search_sql(
        filter_by_documents=filter_by_documents,
        filter_by_metadata=filter_by_metadata,
    )
    for filter_by_documents, filter_by_metadata in product((False, True), repeat=2)
}
_LEXICAL_SEARCH_SQL_BY_FILTERS = {
    (filter_by_documents, filter_by_metadata): _build_lexical_search_sql(
        filter_by_documents=filter_by_documents,
        filter_by_metadata=filter_by_metadata,
    )
    for filter_by_documents, filter_by_metadata in product((False, True), repeat=2)
}

SEARCH_SQL = _SEARCH_SQL_BY_FILTERS[(False, False)]
SEARCH_BY_DOCUMENTS_SQL = _SEARCH_SQL_BY_FILTERS[(True, False)]
LEXICAL_SEARCH_SQL = _LEXICAL_SEARCH_SQL_BY_FILTERS[(False, False)]
LEXICAL_SEARCH_BY_DOCUMENTS_SQL = _LEXICAL_SEARCH_SQL_BY_FILTERS[(True, False)]

FETCH_CHUNKS_BY_INDICES_SQL = """
SELECT
    c.document_id,
    c.chunk_index,
    c.page_start,
    c.page_end,
    c.text_content,
    p.metadata->>'unit_type' AS unit_type
FROM UNNEST(%(document_ids)s::uuid[], %(chunk_indices)s::integer[])
    AS req(document_id, chunk_index)
JOIN document_chunks AS c
  ON c.document_id = req.document_id
 AND c.chunk_index = req.chunk_index
JOIN documents AS d
  ON d.id = c.document_id
JOIN tenants AS tn
  ON tn.id = d.tenant_id
LEFT JOIN document_pages AS p
  ON p.document_id = c.document_id
 AND p.page_number = c.page_start
WHERE d.tenant_id = %(tenant_id)s
  AND tn.is_active
  AND d.status = 'completed'
  AND EXISTS (
      SELECT 1
      FROM tasks AS t
      WHERE t.document_id = d.id
        AND t.tenant_id = d.tenant_id
        AND t.task_type = 'document.embed'
        AND t.status = 'completed'
  )
ORDER BY c.document_id, c.chunk_index
"""


def _hybrid_candidate_limit(limit: int) -> int:
    return min(
        max(limit * HYBRID_CANDIDATE_MULTIPLIER, HYBRID_MIN_CANDIDATES),
        HYBRID_MAX_CANDIDATES,
    )


def filter_min_score(
    results: tuple[SearchResult, ...],
    min_score: float | None,
) -> tuple[SearchResult, ...]:
    if min_score is None:
        return results
    return tuple(result for result in results if result.score >= min_score)


def _rows_to_search_results(rows: list[tuple[Any, ...]]) -> tuple[SearchResult, ...]:
    return tuple(
        SearchResult(
            document_id=row[0],
            filename=row[1],
            chunk_index=row[2],
            page_start=row[3],
            page_end=row[4],
            content=row[5],
            score=float(row[6]),
        )
        for row in rows
    )

def _fuse_rrf(
    semantic_results: tuple[SearchResult, ...],
    lexical_results: tuple[SearchResult, ...],
    limit: int,
    min_score: float | None = None,
) -> tuple[SearchResult, ...]:
    if limit <= 0 or (not semantic_results and not lexical_results):
        return ()

    entries: dict[tuple[UUID, int], list[Any]] = {}
    for branch in (semantic_results, lexical_results):
        for rank, item in enumerate(branch, start=1):
            key = (item.document_id, item.chunk_index)
            contribution = 1.0 / (RRF_K + rank)
            existing = entries.get(key)
            if existing is None:
                entries[key] = [item, contribution, rank]
            else:
                existing[1] += contribution
                if rank < existing[2]:
                    existing[2] = rank

    max_rrf = 2.0 / (RRF_K + 1)
    ranked = sorted(
        (
            (replace(item, score=raw_rrf / max_rrf), best_rank)
            for item, raw_rrf, best_rank in entries.values()
        ),
        key=lambda pair: (
            -pair[0].score,
            pair[1],
            str(pair[0].document_id),
            pair[0].chunk_index,
        ),
    )
    top_results = tuple(item for item, _ in ranked[:limit])
    return filter_min_score(top_results, min_score)

def create_search_pool(settings: Settings) -> ConnectionPool:
    return ConnectionPool(
        conninfo=settings.database_url,
        min_size=settings.db_pool.min_size,
        max_size=settings.db_pool.max_size,
        timeout=settings.db_pool.timeout_seconds,
        kwargs={"autocommit": True},
        configure=register_vector,
        open=False,
    )


class SearchRepository:
    def __init__(
        self,
        connection_factory: Callable[[], psycopg.Connection] | None = None,
        *,
        pool: Any | None = None,
    ) -> None:
        if (connection_factory is None) == (pool is None):
            raise ValueError(
                "SearchRepository requires exactly one of connection_factory or pool"
            )
        self._connection_factory = connection_factory
        self._pool = pool
        self._pool_opened = False

    def open(self) -> None:
        if self._pool is not None and not self._pool_opened:
            self._pool.open()
            self._pool_opened = True

    def close(self) -> None:
        if self._pool is not None and self._pool_opened:
            self._pool.close()
            self._pool_opened = False

    @contextmanager
    def _connection(self):
        if self._pool is not None:
            self.open()
            with self._pool.connection() as connection:
                yield connection
            return
        connection = self._open()
        try:
            yield connection
        finally:
            connection.close()

    def ping(self) -> None:
        with self._connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()

    def tenant_is_active(self, tenant_id: UUID) -> bool:
        with self._connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT is_active FROM tenants WHERE id = %(tenant_id)s",
                    {"tenant_id": tenant_id},
                )
                row = cursor.fetchone()
        return bool(row and row[0])

    def search(
        self,
        tenant_id: UUID,
        vector: tuple[float, ...],
        limit: int,
        model_name: str,
        embedder_version: str,
        document_ids: tuple[UUID, ...] | None = None,
        min_score: float | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> tuple[SearchResult, ...]:
        parameters: dict[str, Any] = {
            "query_vector": Vector(list(vector)),
            "tenant_id": tenant_id,
            "model_name": model_name,
            "embedder_version": embedder_version,
            "limit": limit,
        }
        if document_ids is not None:
            parameters["document_ids"] = list(document_ids)
        if metadata_filter is not None:
            parameters["metadata_filter"] = json.dumps(metadata_filter)
        sql = _SEARCH_SQL_BY_FILTERS[
            (document_ids is not None, metadata_filter is not None)
        ]
        with self._connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, parameters)
                rows = cursor.fetchall()
        results = _rows_to_search_results(rows)
        return filter_min_score(results, min_score)

    def search_hybrid(
        self,
        tenant_id: UUID,
        query_text: str,
        vector: tuple[float, ...],
        limit: int,
        model_name: str,
        embedder_version: str,
        document_ids: tuple[UUID, ...] | None = None,
        min_score: float | None = None,
        metadata_filter: dict[str, Any] | None = None,
    ) -> tuple[SearchResult, ...]:
        """Run semantic and lexical queries on one connection and fuse with RRF."""
        candidate_limit = _hybrid_candidate_limit(limit)
        common: dict[str, Any] = {
            "tenant_id": tenant_id,
            "model_name": model_name,
            "embedder_version": embedder_version,
            "limit": candidate_limit,
        }
        if document_ids is not None:
            common["document_ids"] = list(document_ids)
        if metadata_filter is not None:
            common["metadata_filter"] = json.dumps(metadata_filter)
        filter_key = (document_ids is not None, metadata_filter is not None)
        semantic_sql = _SEARCH_SQL_BY_FILTERS[filter_key]
        lexical_sql = _LEXICAL_SEARCH_SQL_BY_FILTERS[filter_key]

        semantic_params = {**common, "query_vector": Vector(list(vector))}
        lexical_params = {**common, "query_text": query_text}

        with self._connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(semantic_sql, semantic_params)
                semantic_rows = cursor.fetchall()
                cursor.execute(lexical_sql, lexical_params)
                lexical_rows = cursor.fetchall()

        return _fuse_rrf(
            _rows_to_search_results(semantic_rows),
            _rows_to_search_results(lexical_rows),
            limit,
            min_score,
        )

    def fetch_chunks_by_indices(
        self,
        tenant_id: UUID,
        keys: Sequence[tuple[UUID, int]],
    ) -> tuple[ChunkRecord, ...]:
        unique_keys = list(
            dict.fromkeys((doc_id, idx) for doc_id, idx in keys if idx >= 0)
        )
        if not unique_keys:
            return ()
        parameters = {
            "tenant_id": tenant_id,
            "document_ids": [doc_id for doc_id, _ in unique_keys],
            "chunk_indices": [idx for _, idx in unique_keys],
        }
        with self._connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(FETCH_CHUNKS_BY_INDICES_SQL, parameters)
                rows = cursor.fetchall()
        return tuple(
            ChunkRecord(
                document_id=row[0],
                chunk_index=row[1],
                page_start=row[2],
                page_end=row[3],
                content=row[4],
                unit_type=row[5],
            )
            for row in rows
        )

    def _open(self) -> psycopg.Connection:
        assert self._connection_factory is not None
        connection = self._connection_factory()
        try:
            register_vector(connection)
        except Exception:
            connection.close()
            raise
        return connection
