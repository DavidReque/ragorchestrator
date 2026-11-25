from collections.abc import Callable
from dataclasses import dataclass
import json
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Json

MAX_ERROR_MESSAGE_LENGTH = 1024
ATTEMPT_LIMIT_MESSAGE = "maximum processing attempts reached"


@dataclass(frozen=True)
class ClaimResult:
    claimed: bool
    terminal: bool
    attempts: int
    payload: dict[str, Any] | None


class BaseTaskRepository:
    _ATTEMPT_LIMIT_MESSAGE = ATTEMPT_LIMIT_MESSAGE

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

    def close(self) -> None:
        return None

    @staticmethod
    def _requeue_processing_task(cursor: Any, event: Any, message: str) -> None:
        cursor.execute(
            """
            UPDATE tasks
            SET status = 'queued', error_message = %s,
                updated_at = NOW()
            WHERE id = %s AND document_id = %s
              AND tenant_id = %s AND status = 'processing'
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

    @staticmethod
    def _enqueue_downstream_task(
        cursor: Any,
        *,
        tenant_id: Any,
        document_id: Any,
        task_type: str,
        task_payload: dict[str, Any],
        event_type: str,
        build_event: Callable[[Any, Any, Any], Any],
        missing_task_error: str,
    ) -> None:
        downstream_task_id = uuid4()
        cursor.execute(
            """
            INSERT INTO tasks (
                id, tenant_id, document_id, task_type, status,
                attempts, queued_at, payload
            )
            VALUES (%s, %s, %s, %s, 'queued', 0, NOW(), %s)
            ON CONFLICT (document_id, task_type) DO NOTHING
            RETURNING id
            """,
            (
                downstream_task_id,
                tenant_id,
                document_id,
                task_type,
                Json(task_payload),
            ),
        )
        inserted = cursor.fetchone()
        if inserted is None:
            cursor.execute(
                """
                SELECT id FROM tasks
                WHERE document_id = %s AND task_type = %s
                FOR UPDATE
                """,
                (document_id, task_type),
            )
            existing = cursor.fetchone()
            if existing is None:
                raise RuntimeError(missing_task_error)
            downstream_task_id = existing[0]
        else:
            downstream_task_id = inserted[0]

        downstream_event = build_event(downstream_task_id, document_id, tenant_id)
        downstream_payload = json.loads(downstream_event.model_dump_json())
        cursor.execute(
            """
            INSERT INTO outbox_events (
                id, task_id, event_type, payload, status, attempts
            )
            VALUES (%s, %s, %s, %s, 'pending', 0)
            ON CONFLICT (task_id, event_type) DO NOTHING
            """,
            (
                uuid4(),
                downstream_task_id,
                event_type,
                Json(downstream_payload),
            ),
        )

    def _fail_task_with(
        self,
        event: Any,
        message: str,
        *,
        lock_fn: Callable[[Any, Any], Any],
        not_found_message: str,
        mark_failed_fn: Callable[[Any, Any, str], None],
    ) -> None:
        bounded_message = message[:MAX_ERROR_MESSAGE_LENGTH]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = lock_fn(cursor, event)
                if task is None:
                    raise ValueError(not_found_message)

                status, _, _ = task
                if status in {"failed", "completed"}:
                    return

                mark_failed_fn(cursor, event, bounded_message)

    def _retry_or_fail_with(
        self,
        event: Any,
        message: str,
        max_attempts: int,
        *,
        lock_fn: Callable[[Any, Any], Any],
        not_found_message: str,
        mark_failed_fn: Callable[[Any, Any, str], None],
    ) -> bool:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")

        bounded_message = message[:MAX_ERROR_MESSAGE_LENGTH]
        with self._connection_factory() as connection:
            with connection.cursor() as cursor:
                task = lock_fn(cursor, event)
                if task is None:
                    raise ValueError(not_found_message)

                status, attempts, _ = task
                if status in {"completed", "failed"}:
                    return False
                if status != "processing":
                    raise ValueError(f"task is not processing: {status}")

                if attempts < max_attempts:
                    self._requeue_processing_task(cursor, event, bounded_message)
                    return True

                mark_failed_fn(cursor, event, bounded_message)
                return False
