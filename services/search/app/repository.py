from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import psycopg
from pgvector import Vector
from pgvector.psycopg import register_vector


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
SEARCH_SQL = """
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
  AND tn.is_active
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

SEARCH_BY_DOCUMENTS_SQL = """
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
  AND d.id = ANY(%(document_ids)s)
  AND tn.is_active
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


# Repository class for searching documents in the database
class SearchRepository:
    def __init__(
        self, connection_factory: Callable[[], psycopg.Connection]
    ) -> None:
        self._connection_factory = connection_factory

    def ping(self) -> None:
        connection = self._open()
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")
                cursor.fetchone()
        finally:
            connection.close()

    def tenant_is_active(self, tenant_id: UUID) -> bool:
        connection = self._open()
        try:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT is_active FROM tenants WHERE id = %(tenant_id)s",
                    {"tenant_id": tenant_id},
                )
                row = cursor.fetchone()
        finally:
            connection.close()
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
        connection = self._open()
        try:
            with connection.cursor() as cursor:
                cursor.execute(sql, parameters)
                rows = cursor.fetchall()
        finally:
            connection.close()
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
        connection = self._connection_factory()
        try:
            register_vector(connection)
        except Exception:
            connection.close()
            raise
        return connection
