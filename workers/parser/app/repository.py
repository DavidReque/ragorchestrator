from dataclasses import dataclass
from typing import Any, Callable

import psycopg
from psycopg.types.json import Json

from .event import ProcessEvent
from .extractor import ExtractionResult


@dataclass(frozen=True)
class ClaimResult:
    claimed: bool
    terminal: bool
    in_progress: bool
    storage_path: str | None
    attempts: int


class ProcessingRepository:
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

    def claim_task(self, event: ProcessEvent) -> ClaimResult:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    return ClaimResult(False, False, False, None, 0)

                status, attempts, storage_path = task
                if status in {"completed", "failed"}:
                    return ClaimResult(
                        False, True, False, storage_path, attempts
                    )
                if status == "processing":
                    if attempts >= self._max_attempts:
                        self._mark_failed(
                            cursor,
                            event,
                            self._ATTEMPT_LIMIT_MESSAGE,
                            task_statuses=("queued", "processing"),
                            document_statuses=("pending", "processing"),
                        )
                        return ClaimResult(
                            False, True, False, storage_path, attempts
                        )
                    cursor.execute(
                        """
                        UPDATE tasks
                        SET status = 'processing', attempts = attempts + 1,
                            error_message = NULL, updated_at = NOW()
                        WHERE id = %s AND document_id = %s AND tenant_id = %s
                          AND status = 'processing'
                        RETURNING attempts
                        """,
                        (event.task_id, event.document_id, event.tenant_id),
                    )
                    reclaimed = cursor.fetchone()
                    if reclaimed is None:
                        raise RuntimeError("processing task disappeared while reclaiming")
                    return ClaimResult(
                        True, False, False, storage_path, reclaimed[0]
                    )
                if status != "queued":
                    return ClaimResult(False, False, False, storage_path, attempts)

                if attempts >= self._max_attempts:
                    self._mark_failed(
                        cursor,
                        event,
                        self._ATTEMPT_LIMIT_MESSAGE,
                        task_statuses=("queued", "processing"),
                        document_statuses=("pending", "processing"),
                    )
                    return ClaimResult(False, True, False, storage_path, attempts)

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
                    return ClaimResult(False, False, False, storage_path, attempts)

                cursor.execute(
                    """
                    UPDATE documents
                    SET status = 'processing', updated_at = NOW()
                    WHERE id = %s AND tenant_id = %s
                    """,
                    (event.document_id, event.tenant_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("document disappeared while claiming task")

                return ClaimResult(
                    True, False, False, storage_path, claimed[0]
                )

    def complete_task(
        self,
        event: ProcessEvent,
        result: ExtractionResult,
        parser_version: str,
    ) -> None:
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("processing task not found")

                status, _, _ = task
                if status == "completed":
                    return
                if status != "processing":
                    raise ValueError(f"task is not processing: {status}")

                cursor.execute(
                    "DELETE FROM document_pages WHERE document_id = %s",
                    (event.document_id,),
                )
                for page in result.pages:
                    cursor.execute(
                        """
                        INSERT INTO document_pages (
                            document_id, page_number, text_content, metadata
                        )
                        VALUES (%s, %s, %s, %s)
                        """,
                        (
                            event.document_id,
                            page.page_number,
                            page.text_content,
                            Json(page.metadata),
                        ),
                    )

                cursor.execute(
                    """
                    UPDATE documents
                    SET status = 'completed', metadata = %s, page_count = %s,
                        parser_version = %s, processed_at = NOW(),
                        error_message = NULL, updated_at = NOW()
                    WHERE id = %s AND status = 'processing'
                    """,
                    (
                        Json(result.metadata),
                        len(result.pages),
                        parser_version,
                        event.document_id,
                    ),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("document is not processing")

                cursor.execute(
                    """
                    UPDATE tasks
                    SET status = 'completed', error_message = NULL,
                        updated_at = NOW()
                    WHERE id = %s AND document_id = %s AND status = 'processing'
                    """,
                    (event.task_id, event.document_id),
                )
                if cursor.rowcount != 1:
                    raise RuntimeError("task is not processing")

    def fail_task(self, event: ProcessEvent, message: str) -> None:
        bounded_message = message[:1024]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("processing task not found")

                status, _, _ = task
                if status == "failed":
                    return
                if status == "completed":
                    return
                self._mark_failed(cursor, event, bounded_message)

    def retry_or_fail(
        self,
        event: ProcessEvent,
        message: str,
        max_attempts: int,
    ) -> bool:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")

        bounded_message = message[:1024]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = self._locked_task(cursor, event)
                if task is None:
                    raise ValueError("processing task not found")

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
    def _locked_task(cursor, event: ProcessEvent):
        cursor.execute(
            """
            SELECT t.status, t.attempts, d.storage_path
            FROM tasks AS t
            JOIN documents AS d ON d.id = t.document_id
            WHERE t.id = %s
              AND t.document_id = %s
              AND t.tenant_id = %s
              AND d.id = %s
              AND d.tenant_id = %s
              AND t.task_type = 'document.parse'
            FOR UPDATE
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
    def _mark_failed(
        cursor,
        event: ProcessEvent,
        message: str,
        *,
        task_statuses: tuple[str, ...] = ("processing",),
        document_statuses: tuple[str, ...] = ("processing",),
    ) -> None:
        document_placeholders = ", ".join("%s" for _ in document_statuses)
        cursor.execute(
            f"""
            UPDATE documents
            SET status = 'failed', error_message = %s, updated_at = NOW()
            WHERE id = %s AND tenant_id = %s
              AND status IN ({document_placeholders})
            """,
            (message, event.document_id, event.tenant_id, *document_statuses),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("document is not processing")

        task_placeholders = ", ".join("%s" for _ in task_statuses)
        cursor.execute(
            f"""
            UPDATE tasks
            SET status = 'failed', error_message = %s, updated_at = NOW()
            WHERE id = %s AND document_id = %s AND tenant_id = %s
              AND status IN ({task_placeholders})
            """,
            (
                message,
                event.task_id,
                event.document_id,
                event.tenant_id,
                *task_statuses,
            ),
        )
        if cursor.rowcount != 1:
            raise RuntimeError("task is not processing")
