from dataclasses import dataclass

from pgvector import Vector

from rag_worker_shared.repository import BaseTaskRepository, ClaimResult

from .config import EmbeddingConfig
from .event import EmbedEvent
from .provider import EmbeddedChunk

__all__ = ["ChunkInput", "ClaimResult", "EmbeddingRepository"]


@dataclass(frozen=True)
class ChunkInput:
    chunk_index: int
    text_content: str
    content_hash: str


class EmbeddingRepository(BaseTaskRepository):
    def claim_task(self, event: EmbedEvent) -> ClaimResult:
        return self._claim_payload_task(event, "document.embed")

    def fetch_chunks(self, event: EmbedEvent) -> tuple[ChunkInput, ...]:
        with self._transaction() as connection:
            with connection.cursor() as cursor:
                self._assert_document_completed(
                    cursor, event, "document.embed", "embedding task not found"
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
        with self._transaction() as connection:
            with connection.cursor() as cursor:
                task = self._lock_payload_task(cursor, event, "document.embed")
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
                            Vector(chunk.vector),  # pgvector expects a Vector type for embeddings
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
        self._fail_task_with(
            event,
            message,
            lock_fn=lambda cursor, ev: self._lock_payload_task(
                cursor, ev, "document.embed"
            ),
            not_found_message="embedding task not found",
            mark_failed_fn=self._mark_payload_task_failed,
        )

    def retry_or_fail(
        self, event: EmbedEvent, message: str, max_attempts: int
    ) -> bool:
        return self._retry_or_fail_with(
            event,
            message,
            max_attempts,
            lock_fn=lambda cursor, ev: self._lock_payload_task(
                cursor, ev, "document.embed"
            ),
            not_found_message="embedding task not found",
            mark_failed_fn=self._mark_payload_task_failed,
        )
