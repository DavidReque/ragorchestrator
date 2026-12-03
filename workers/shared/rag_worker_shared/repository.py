from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import json
import time
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Json

MAX_ERROR_MESSAGE_LENGTH = 1024
ATTEMPT_LIMIT_MESSAGE = "maximum processing attempts reached"
IDLE_CHECK_SECONDS = 30.0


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
        *,
        clock: Callable[[], float] = time.monotonic,
        idle_check_seconds: float = IDLE_CHECK_SECONDS,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be positive")
        self._connection_factory = connection_factory or (
            lambda: psycopg.connect(database_url)
        )
        self._max_attempts = max_attempts
        self._connection: Any | None = None
        self._last_used_at: float | None = None
        self._clock = clock
        self._idle_check_seconds = idle_check_seconds

    def close(self) -> None:
        if self._connection is not None:
            close_fn = getattr(self._connection, "close", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    pass
            self._connection = None
            self._last_used_at = None

    def _acquire_connection(self) -> Any:
        if (
            self._connection is None
            or bool(getattr(self._connection, "closed", False))
            or bool(getattr(self._connection, "broken", False))
        ):
            self.close()
            self._connection = self._connection_factory()
            return self._connection

        if (
            self._last_used_at is not None
            and (self._clock() - self._last_used_at) >= self._idle_check_seconds
            and callable(getattr(self._connection, "rollback", None))
        ):
            try:
                with self._connection.cursor() as cursor:
                    cursor.execute("SELECT 1")
                self._connection.rollback()
            except psycopg.Error:
                self.close()
                self._connection = self._connection_factory()

        return self._connection

    # This context manager handles acquiring a database connection, yielding it for use, and ensuring that transactions are properly committed or rolled back. It also manages connection state, closing the connection if it becomes invalid or encounters errors.
    @contextmanager
    def _transaction(self) -> Iterator[Any]:
        connection = self._acquire_connection()
        try:
            yield connection
            commit_fn = getattr(connection, "commit", None)
            if callable(commit_fn):
                commit_fn()
        except psycopg.OperationalError:
            self.close()
            raise
        except Exception:
            rollback_failed = False
            rollback_fn = getattr(connection, "rollback", None)
            if callable(rollback_fn):
                try:
                    rollback_fn()
                except psycopg.Error:
                    rollback_failed = True
            if (
                rollback_failed
                or bool(getattr(connection, "closed", False))
                or bool(getattr(connection, "broken", False))
            ):
                self.close()
            else:
                self._last_used_at = self._clock()
            raise
        else:
            if bool(getattr(connection, "closed", False)) or bool(
                getattr(connection, "broken", False)
            ):
                self.close()
            else:
                self._last_used_at = self._clock()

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
        with self._transaction() as connection:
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
        with self._transaction() as connection:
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
