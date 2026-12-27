from rag_worker_shared.repository import BaseTaskRepository, ClaimResult

from .chunker import ChunkResult, PageInput
from .config import EmbeddingConfig
from .event import ChunkEvent, build_embed_event

__all__ = ["ChunkingRepository", "ClaimResult"]


class ChunkingRepository(BaseTaskRepository):
    def claim_task(self, event: ChunkEvent) -> ClaimResult:
        return self._claim_payload_task(event, "document.chunk")

    def fetch_pages(self, event: ChunkEvent) -> tuple[PageInput, ...]:
        with self._transaction() as connection:
            with connection.cursor() as cursor:
                self._assert_document_completed(
                    cursor, event, "document.chunk", "chunking task not found"
                )

                cursor.execute(
                    """
                    SELECT page_number, text_content, metadata
                    FROM document_pages
                    WHERE document_id = %s
                    ORDER BY page_number
                    """,
                    (event.document_id,),
                )
                return tuple(
                    PageInput(
                        page_number=row[0],
                        text_content=row[1],
                        metadata=row[2] or {},
                    )
                    for row in cursor.fetchall()
                )

    def complete_task(
        self,
        event: ChunkEvent,
        chunks: tuple[ChunkResult, ...],
        embedding: EmbeddingConfig,
    ) -> None:
        with self._transaction() as connection:
            with connection.cursor() as cursor:
                task = self._lock_payload_task(cursor, event, "document.chunk")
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
            lock_fn=lambda cursor, ev: self._lock_payload_task(
                cursor, ev, "document.chunk"
            ),
            not_found_message="chunking task not found",
            mark_failed_fn=self._mark_payload_task_failed,
        )

    def retry_or_fail(
        self, event: ChunkEvent, message: str, max_attempts: int
    ) -> bool:
        return self._retry_or_fail_with(
            event,
            message,
            max_attempts,
            lock_fn=lambda cursor, ev: self._lock_payload_task(
                cursor, ev, "document.chunk"
            ),
            not_found_message="chunking task not found",
            mark_failed_fn=self._mark_payload_task_failed,
        )
