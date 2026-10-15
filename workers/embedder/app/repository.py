from dataclasses import dataclass
from typing import Any, Callable

import psycopg
from pgvector import Vector
from psycopg.types.json import Json

from .config import EmbeddingConfig
from .event import EmbedEvent
from .provider import EmbeddedChunk


@dataclass(frozen=True)
class ChunkInput:
    chunk_index: int
    text_content: str
    content_hash: str


@dataclass(frozen=True)
class ClaimResult:
    claimed: bool
    terminal: bool
    attempts: int
    payload: dict[str, Any] | None


class EmbeddingRepository:
    _ATTEMPT_LIMIT_MESSAGE = "maximum processing attempts reached"

    def __init__(
        self,
        database_url: str,
        connection_factory: Callable[[], Any] | None = None,
        max_attempts: int = 3,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self._connection_factory = connection_factory or (
            lambda: psycopg.connect(database_url)
        )
        self._max_attempts = max_attempts

    def claim_task(self, event: EmbedEvent) -> ClaimResult:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    return ClaimResult(False, False, 0, None)

                status, attempts, payload = task

                if status in {"completed", "failed"}:
                    return ClaimResult(False, True, attempts, payload)

                if attempts >= self._max_attempts:
                    self._mark_failed(
                        cursor, event, self._ATTEMPT_LIMIT_MESSAGE
                    )
                    return ClaimResult(False, True, attempts, payload)

                cursor.execute(
                    """
                    UPDATE tasks
                    SET status = 'processing', attempts = attempts + 1,
                        error_message = NULL, updated_at = NOW()
                    WHERE id = %s AND document_id = %s AND tenant_id = %s
                      AND status IN ('queued', 'processing')
                    RETURNING attempts
                    """,
                    (event.task_id, event.document_id, event.tenant_id),
                )
                claimed = cursor.fetchone()
                if claimed is None:
                    return ClaimResult(False, False, attempts, payload)
                return ClaimResult(True, False, claimed[0], payload)

    def fetch_chunks(self, event: EmbedEvent) -> tuple[ChunkInput, ...]:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT d.status
                    FROM documents AS d
                    JOIN tasks AS t ON t.document_id = d.id
                    WHERE t.id = %s
                      AND t.document_id = %s
                      AND t.tenant_id = %s
                      AND d.id = %s
                      AND d.tenant_id = %s
                      AND t.task_type = 'document.embed'
                    """,
                    (
                        event.task_id,
                        event.document_id,
                        event.tenant_id,
                        event.document_id,
                        event.tenant_id,
                    ),
                )
                row = cursor.fetchone()
                if row is None:
                    raise ValueError("embedding task not found")
                if row[0] != "completed":
                    raise ValueError(
                        f"document is not completed: {row[0]}"
                    )

                cursor.execute(
                    """
                    SELECT chunk_index, text_content, content_hash
                    FROM document_chunks
                    WHERE document_id = %s
                    ORDER BY chunk_index
                    """,
                    (event.document_id,),
                )
                return tuple(
                    ChunkInput(
                        chunk_index=row[0],
                        text_content=row[1],
                        content_hash=row[2],
                    )
                    for row in cursor.fetchall()
                )

    def complete_task(
        self,
        event: EmbedEvent,
        embeddings: tuple[EmbeddedChunk, ...],
        config: EmbeddingConfig,
    ) -> None:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("embedding task not found")

                status, _, _ = task
                if status == "completed":
                    return
                if status != "processing":
                    raise ValueError(f"task is not processing: {status}")

                cursor.execute(
                    "DELETE FROM document_embeddings WHERE document_id = %s",
                    (event.document_id,),
                )
                for chunk in embeddings:
                    cursor.execute(
                        """
                        INSERT INTO document_embeddings (
                            document_id, chunk_index, embedding,
                            content_hash, model_name, embedder_version
                        )
                        VALUES (%s, %s, %s, %s, %s, %s)
                        """,
                        (
                            event.document_id,
                            chunk.chunk_index,
                            Vector(chunk.vector), # pgvector expects a Vector type for embeddings
                            chunk.content_hash,
                            config.model_name,
                            config.version,
                        ),
                    )

                cursor.execute(
                    """
                    UPDATE tasks
                    SET status = 'completed', error_message = NULL,
                        updated_at = NOW()
                    WHERE id = %s AND document_id = %s AND tenant_id = %s
                      AND status = 'processing'
                    """,
                    (event.task_id, event.document_id, event.tenant_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("task is not processing")

    def fail_task(self, event: EmbedEvent, message: str) -> None:
        bounded_message = message[:1024]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("embedding task not found")

                status, _, _ = task
                if status == "failed":
                    return
                if status == "completed":
                    return

                self._mark_failed(cursor, event, bounded_message)

    def retry_or_fail(
        self, event: EmbedEvent, message: str, max_attempts: int
    ) -> bool:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")

        bounded_message = message[:1024]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("embedding task not found")

                status, attempts, _ = task
                if status in {"completed", "failed"}:
                    return False
                if status != "processing":
                    raise ValueError(f"task is not processing: {status}")

                if attempts < max_attempts:
                    cursor.execute(
                        """
                        UPDATE tasks
                        SET status = 'queued', error_message = %s,
                            updated_at = NOW()
                        WHERE id = %s AND document_id = %s
                          AND tenant_id = %s AND status = 'processing'
                        """,
                        (
                            bounded_message,
                            event.task_id,
                            event.document_id,
                            event.tenant_id,
                        ),
                    )
                    if cursor.rowcount != 1:
                        raise RuntimeError("task is not processing")
                    return True

                self._mark_failed(cursor, event, bounded_message)
                return False

    def close(self) -> None:
        return None

    @staticmethod
    def _locked_task(cursor, event: EmbedEvent):
        cursor.execute(
            """
            SELECT t.status, t.attempts, t.payload
            FROM tasks AS t
            JOIN documents AS d ON d.id = t.document_id
            WHERE t.id = %s AND t.document_id = %s AND t.tenant_id = %s
              AND d.id = %s AND d.tenant_id = %s
              AND t.task_type = 'document.embed'
            FOR UPDATE;
            """,
            (
                event.task_id,
                event.document_id,
                event.tenant_id,
                event.document_id,
                event.tenant_id,
            ),
        )
        return cursor.fetchone()

    @staticmethod
    def _mark_failed(cursor, event: EmbedEvent, message: str) -> None:
        cursor.execute(
            """
            UPDATE tasks
            SET status = 'failed', error_message = %s,
                updated_at = NOW()
            WHERE id = %s AND document_id = %s AND tenant_id = %s
              AND status = 'processing'
            """,
            (
                message,
                event.task_id,
                event.document_id,
                event.tenant_id,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("task is not processing")
