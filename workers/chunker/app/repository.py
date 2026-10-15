from dataclasses import dataclass
from typing import Any, Callable
from uuid import uuid4
import json

import psycopg
from psycopg.types.json import Json

from .chunker import ChunkResult, PageInput
from .config import EmbeddingConfig
from .event import ChunkEvent, build_embed_event


@dataclass(frozen=True)
class ClaimResult:
    claimed: bool
    terminal: bool
    attempts: int
    payload: dict[str, Any] | None


class ChunkingRepository:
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

    def claim_task(self, event: ChunkEvent) -> ClaimResult:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    return ClaimResult(False, False, 0, None)

                status, attempts, payload = task
                if status in {"completed", "failed"}:
                    return ClaimResult(False, True, attempts, payload)
                if status != "queued":
                    return ClaimResult(False, False, attempts, payload)

                cursor.execute(
                    """
                    UPDATE tasks
                    SET status = 'processing', attempts = attempts + 1,
                        error_message = NULL, updated_at = NOW()
                    WHERE id = %s AND document_id = %s AND tenant_id = %s
                      AND status = 'queued'
                    RETURNING attempts
                    """,
                    (event.task_id, event.document_id, event.tenant_id),
                )
                claimed = cursor.fetchone()
                if claimed is None:
                    return ClaimResult(False, False, attempts, payload)
                return ClaimResult(True, False, claimed[0], payload)

    def fetch_pages(self, event: ChunkEvent) -> tuple[PageInput, ...]:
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
                      AND t.task_type = 'document.chunk'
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
                    raise ValueError("chunking task not found")
                if row[0] != "completed":
                    raise ValueError(
                        f"document is not completed: {row[0]}"
                    )

                cursor.execute(
                    """
                    SELECT page_number, text_content
                    FROM document_pages
                    WHERE document_id = %s
                    ORDER BY page_number
                    """,
                    (event.document_id,),
                )
                return tuple(
                    PageInput(page_number=row[0], text_content=row[1])
                    for row in cursor.fetchall()
                )

    def complete_task(
        self,
        event: ChunkEvent,
        chunks: tuple[ChunkResult, ...],
        embedding: EmbeddingConfig,
    ) -> None:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("chunking task not found")

                status, _, _ = task
                if status == "completed":
                    return
                if status != "processing":
                    raise ValueError(f"task is not processing: {status}")

                cursor.execute(
                    "DELETE FROM document_chunks WHERE document_id = %s",
                    (event.document_id,),
                )
                for chunk in chunks:
                    cursor.execute(
                        """
                        INSERT INTO document_chunks (
                            document_id, chunk_index, text_content,
                            page_start, page_end, char_start, char_end,
                            content_hash, chunker_version
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            event.document_id,
                            chunk.chunk_index,
                            chunk.text_content,
                            chunk.page_start,
                            chunk.page_end,
                            chunk.char_start,
                            chunk.char_end,
                            chunk.content_hash,
                            chunk.chunker_version,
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

                embed_task_id = uuid4()
                cursor.execute(
                    """
                    INSERT INTO tasks (
                        id, tenant_id, document_id, task_type, status,
                        attempts, queued_at, payload
                    )
                    VALUES (%s, %s, %s, 'document.embed', 'queued', 0, NOW(), %s)
                    ON CONFLICT (document_id, task_type) DO NOTHING
                    RETURNING id;
                    """,
                    (
                        embed_task_id,
                        event.tenant_id,
                        event.document_id,
                        Json(embedding.as_payload()),
                    ),
                )
                inserted = cursor.fetchone()
                if inserted is None:
                    cursor.execute(
                        """
                        SELECT id FROM tasks
                        WHERE document_id = %s AND task_type = 'document.embed'
                        FOR UPDATE
                        """,
                        (event.document_id,),
                    )
                    existing = cursor.fetchone()
                    if existing is None:
                        raise RuntimeError("embed task disappeared")
                    embed_task_id = existing[0]
                else:
                    embed_task_id = inserted[0]

                embed_event = build_embed_event(
                    embed_task_id, event.document_id, event.tenant_id
                )
                embed_payload = json.loads(embed_event.model_dump_json())
                cursor.execute(
                    """
                    INSERT INTO outbox_events (
                        id, task_id, event_type, payload, status, attempts
                    )
                    VALUES (%s, %s, 'document.embed', %s, 'pending', 0)
                    ON CONFLICT (task_id, event_type) DO NOTHING
                    """,
                    (
                        uuid4(),
                        embed_task_id,
                        Json(embed_payload),
                    ),
                )

    def fail_task(self, event: ChunkEvent, message: str) -> None:
        bounded_message = message[:1024]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("chunking task not found")

                status, _, _ = task
                if status == "failed":
                    return
                if status == "completed":
                    return

                cursor.execute(
                    """
                    UPDATE tasks
                    SET status = 'failed', error_message = %s,
                        updated_at = NOW()
                    WHERE id = %s AND document_id = %s AND tenant_id = %s
                      AND status = 'processing'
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

    def retry_or_fail(
        self, event: ChunkEvent, message: str, max_attempts: int
    ) -> bool:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")

        bounded_message = message[:1024]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("chunking task not found")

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

                cursor.execute(
                    """
                    UPDATE tasks
                    SET status = 'failed', error_message = %s,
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
                return False

    def close(self) -> None:
        return None

    @staticmethod
    def _locked_task(cursor, event: ChunkEvent):
        cursor.execute(
            """
            SELECT t.status, t.attempts, t.payload
            FROM tasks AS t
            JOIN documents AS d ON d.id = t.document_id
            WHERE t.id = %s AND t.document_id = %s AND t.tenant_id = %s
              AND d.id = %s AND d.tenant_id = %s AND t.task_type = 'document.chunk'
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
