from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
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


# SQL query for searching documents
def _build_search_sql(*, filter_by_documents: bool) -> str:
    document_filter = (
        "  AND d.id = ANY(%(document_ids)s)\n" if filter_by_documents else ""
    )
    return f"""
SELECT
    d.id,
    d.original_filename,
    c.chunk_index,
    c.page_start,
    c.page_end,
    c.text_content,
    1 - (e.embedding <=> %(query_vector)s) AS score
FROM document_embeddings AS e
JOIN document_chunks AS c
  ON c.document_id = e.document_id
 AND c.chunk_index = e.chunk_index
JOIN documents AS d
  ON d.id = c.document_id
JOIN tenants AS tn
  ON tn.id = d.tenant_id
WHERE d.tenant_id = %(tenant_id)s
{document_filter}  AND tn.is_active
  AND d.status = 'completed'
  AND e.model_name = %(model_name)s
  AND e.embedder_version = %(embedder_version)s
  AND EXISTS (
      SELECT 1
      FROM tasks AS t
      WHERE t.document_id = d.id
        AND t.tenant_id = d.tenant_id
        AND t.task_type = 'document.embed'
        AND t.status = 'completed'
  )
ORDER BY e.embedding <=> %(query_vector)s
LIMIT %(limit)s
"""


SEARCH_SQL = _build_search_sql(filter_by_documents=False)
SEARCH_BY_DOCUMENTS_SQL = _build_search_sql(filter_by_documents=True)

# Function to create a connection pool for the search repository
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


# Repository class for searching documents in the database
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
    ) -> tuple[SearchResult, ...]:
        parameters = {
            "query_vector": Vector(list(vector)),
            "tenant_id": tenant_id,
            "model_name": model_name,
            "embedder_version": embedder_version,
            "limit": limit,
        }
        sql = SEARCH_SQL
        if document_ids is not None:
            parameters["document_ids"] = list(document_ids)
            sql = SEARCH_BY_DOCUMENTS_SQL
        with self._connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, parameters)
                rows = cursor.fetchall()
        results = tuple(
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
        if min_score is not None:
            return tuple(result for result in results if result.score >= min_score)
        return results

    def _open(self) -> psycopg.Connection:
        assert self._connection_factory is not None
        connection = self._connection_factory()
        try:
            register_vector(connection)
        except Exception:
            connection.close()
            raise
        return connection
