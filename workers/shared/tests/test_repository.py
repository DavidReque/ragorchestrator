from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from rag_worker_shared.events import TaskEvent, build_task_event
from rag_worker_shared.repository import BaseTaskRepository, ClaimResult


TASK_ID = UUID("11111111-1111-4111-8111-111111111111")
DOCUMENT_ID = UUID("22222222-2222-4222-8222-222222222222")
TENANT_ID = UUID("33333333-3333-4333-8333-333333333333")


class FakeCursor:
    def __init__(self, results=None, rowcount=1):
        self.queries = []
        self.results = list(results or [])
        self.rowcount = rowcount

    def execute(self, sql, params=None):
        self.queries.append((sql, params))

    def fetchone(self):
        if not self.results:
            return None
        return self.results.pop(0)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeConnection:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_base_repository_rejects_non_positive_max_attempts():
    with pytest.raises(ValueError, match="max_attempts must be positive"):
        BaseTaskRepository("postgres://db/rag", max_attempts=0)


def test_claim_result_fields():
    res = ClaimResult(True, False, 1, {"a": 1})
    assert res.claimed is True
    assert res.terminal is False
    assert res.attempts == 1
    assert res.payload == {"a": 1}


def test_requeue_processing_task_checks_rowcount():
    event = SimpleNamespace(task_id=TASK_ID, document_id=DOCUMENT_ID, tenant_id=TENANT_ID)
    cursor_ok = FakeCursor(rowcount=1)
    BaseTaskRepository._requeue_processing_task(cursor_ok, event, "err")
    assert "SET status = 'queued'" in cursor_ok.queries[0][0]

    cursor_bad = FakeCursor(rowcount=0)
    with pytest.raises(RuntimeError, match="task is not processing"):
        BaseTaskRepository._requeue_processing_task(cursor_bad, event, "err")


def test_enqueue_downstream_task_fresh_and_conflict():
    inserted_id = uuid4()
    cursor_fresh = FakeCursor(results=[(inserted_id,)])
    BaseTaskRepository._enqueue_downstream_task(
        cursor_fresh,
        tenant_id=TENANT_ID,
        document_id=DOCUMENT_ID,
        task_type="document.embed",
        task_payload={"k": "v"},
        event_type="document.embed",
        build_event=lambda tid, did, tenid: build_task_event(
            TaskEvent, "document.embed", tid, did, tenid
        ),
        missing_task_error="embed task disappeared",
    )
    assert len(cursor_fresh.queries) == 2
    assert "INSERT INTO tasks" in cursor_fresh.queries[0][0]
    assert "INSERT INTO outbox_events" in cursor_fresh.queries[1][0]
    assert cursor_fresh.queries[1][1][1] == inserted_id

    existing_id = uuid4()
    cursor_conflict = FakeCursor(results=[None, (existing_id,)])
    BaseTaskRepository._enqueue_downstream_task(
        cursor_conflict,
        tenant_id=TENANT_ID,
        document_id=DOCUMENT_ID,
        task_type="document.embed",
        task_payload={"k": "v"},
        event_type="document.embed",
        build_event=lambda tid, did, tenid: build_task_event(
            TaskEvent, "document.embed", tid, did, tenid
        ),
        missing_task_error="embed task disappeared",
    )
    assert len(cursor_conflict.queries) == 3
    assert "SELECT id FROM tasks" in cursor_conflict.queries[1][0]
    assert cursor_conflict.queries[2][1][1] == existing_id

    cursor_missing = FakeCursor(results=[None, None])
    with pytest.raises(RuntimeError, match="embed task disappeared"):
        BaseTaskRepository._enqueue_downstream_task(
            cursor_missing,
            tenant_id=TENANT_ID,
            document_id=DOCUMENT_ID,
            task_type="document.embed",
            task_payload={"k": "v"},
            event_type="document.embed",
            build_event=lambda tid, did, tenid: build_task_event(
                TaskEvent, "document.embed", tid, did, tenid
            ),
            missing_task_error="embed task disappeared",
        )


def test_fail_task_with_and_retry_or_fail_with():
    event = SimpleNamespace(task_id=TASK_ID, document_id=DOCUMENT_ID, tenant_id=TENANT_ID)
    cursor = FakeCursor(rowcount=1)
    repo = BaseTaskRepository(
        "postgres://db/rag",
        connection_factory=lambda: FakeConnection(cursor),
        max_attempts=3,
    )
    marked = []

    repo._fail_task_with(
        event,
        "x" * 2000,
        lock_fn=lambda _c, _e: ("processing", 1, None),
        not_found_message="task not found",
        mark_failed_fn=lambda _c, _e, msg: marked.append(msg),
    )
    assert len(marked) == 1
    assert len(marked[0]) == 1024

    assert (
        repo._retry_or_fail_with(
            event,
            "transient",
            3,
            lock_fn=lambda _c, _e: ("processing", 1, None),
            not_found_message="task not found",
            mark_failed_fn=lambda _c, _e, msg: marked.append(msg),
        )
        is True
    )
    assert (
        repo._retry_or_fail_with(
            event,
            "final",
            3,
            lock_fn=lambda _c, _e: ("processing", 3, None),
            not_found_message="task not found",
            mark_failed_fn=lambda _c, _e, msg: marked.append(msg),
        )
        is False
    )
    assert marked[-1] == "final"
