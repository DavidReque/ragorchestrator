from rag_worker_shared.repository import BaseTaskRepository, ClaimResult

from .chunker import ChunkResult, PageInput
from .config import EmbeddingConfig
from .event import ChunkEvent, build_embed_event

__all__ = ["ChunkingRepository", "ClaimResult"]


class ChunkingRepository(BaseTaskRepository):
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

                self._enqueue_downstream_task(
                    cursor,
                    tenant_id=event.tenant_id,
                    document_id=event.document_id,
                    task_type="document.embed",
                    task_payload=embedding.as_payload(),
                    event_type="document.embed",
                    build_event=build_embed_event,
                    missing_task_error="embed task disappeared",
                )

    def fail_task(self, event: ChunkEvent, message: str) -> None:
        self._fail_task_with(
            event,
            message,
            lock_fn=self._locked_task,
            not_found_message="chunking task not found",
            mark_failed_fn=self._mark_failed,
        )

    def retry_or_fail(
        self, event: ChunkEvent, message: str, max_attempts: int
    ) -> bool:
        return self._retry_or_fail_with(
            event,
            message,
            max_attempts,
            lock_fn=self._locked_task,
            not_found_message="chunking task not found",
            mark_failed_fn=self._mark_failed,
        )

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

    @staticmethod
    def _mark_failed(cursor, event: ChunkEvent, message: str) -> None:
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
