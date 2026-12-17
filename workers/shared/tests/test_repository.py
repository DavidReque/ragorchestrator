from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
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


class _StatefulCursor:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, sql, params=None):
        self._connection.queries.append((sql, params))
        if self._connection.execute_error is not None:
            if callable(self._connection.execute_error):
                self._connection.execute_error(sql, params)
            else:
                raise self._connection.execute_error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class StatefulFakeConnection:
    def __init__(
        self,
        *,
        execute_error=None,
        rollback_error=None,
        commit_error=None,
    ):
        self.commits = 0
        self.rollbacks = 0
        self.closed = False
        self.broken = False
        self.close_calls = 0
        self.queries = []
        self.execute_error = execute_error
        self.rollback_error = rollback_error
        self.commit_error = commit_error

    def cursor(self):
        return _StatefulCursor(self)

    def commit(self):
        if self.commit_error is not None:
            raise self.commit_error
        self.commits += 1

    def rollback(self):
        if self.rollback_error is not None:
            raise self.rollback_error
        self.rollbacks += 1

    def close(self):
        self.closed = True
        self.close_calls += 1


def test_transaction_reuses_single_connection_and_commits_each_block():
    connections = []

    def factory():
        conn = StatefulFakeConnection()
        connections.append(conn)
        return conn

    repo = BaseTaskRepository("postgres://db/rag", connection_factory=factory)

    with repo._transaction() as first_conn:
        assert first_conn is connections[0]

    with repo._transaction() as second_conn:
        assert second_conn is connections[0]

    assert len(connections) == 1
    assert connections[0].commits == 2
    assert connections[0].rollbacks == 0
    assert connections[0].closed is False

    repo.close()
    assert connections[0].closed is True
    assert connections[0].close_calls == 1

    repo.close()
    assert connections[0].close_calls == 1


def test_transaction_rolls_back_on_application_error_and_keeps_connection():
    connections = []

    def factory():
        conn = StatefulFakeConnection()
        connections.append(conn)
        return conn

    repo = BaseTaskRepository("postgres://db/rag", connection_factory=factory)

    with pytest.raises(ValueError, match="bad input"):
        with repo._transaction():
            raise ValueError("bad input")

    assert len(connections) == 1
    assert connections[0].rollbacks == 1
    assert connections[0].commits == 0
    assert connections[0].closed is False

    with repo._transaction() as reused:
        assert reused is connections[0]

    assert len(connections) == 1
    assert connections[0].commits == 1


def test_transaction_discards_connection_on_operational_error_and_reconnects():
    connections = []

    def factory():
        conn = StatefulFakeConnection()
        connections.append(conn)
        return conn

    repo = BaseTaskRepository("postgres://db/rag", connection_factory=factory)

    with pytest.raises(psycopg.OperationalError, match="server closed connection"):
        with repo._transaction():
            raise psycopg.OperationalError("server closed connection")

    assert len(connections) == 1
    assert connections[0].closed is True

    with repo._transaction() as second_conn:
        assert second_conn is connections[1]

    assert len(connections) == 2
    assert connections[1].closed is False
    assert connections[1].commits == 1


def test_transaction_discards_connection_when_rollback_fails_and_preserves_original_error():
    connections = [
        StatefulFakeConnection(
            rollback_error=psycopg.OperationalError("socket dead")
        ),
        StatefulFakeConnection(),
    ]
    created = []

    def factory():
        conn = connections[len(created)]
        created.append(conn)
        return conn

    repo = BaseTaskRepository("postgres://db/rag", connection_factory=factory)

    with pytest.raises(ValueError, match="domain failure"):
        with repo._transaction():
            raise ValueError("domain failure")

    assert len(created) == 1
    assert created[0].closed is True

    with repo._transaction() as fresh_conn:
        assert fresh_conn is connections[1]

    assert len(created) == 2
    assert connections[1].commits == 1


def test_transaction_probes_idle_connection_after_threshold_and_reconnects_if_dead():
    now = [100.0]
    healthy_connections = []

    def healthy_factory():
        conn = StatefulFakeConnection()
        healthy_connections.append(conn)
        return conn

    repo = BaseTaskRepository(
        "postgres://db/rag",
        connection_factory=healthy_factory,
        clock=lambda: now[0],
    )

    with repo._transaction():
        pass

    now[0] += 31.0
    with repo._transaction() as reused:
        assert reused is healthy_connections[0]

    assert len(healthy_connections) == 1
    assert healthy_connections[0].queries == [("SELECT 1", None)]
    assert healthy_connections[0].rollbacks == 1
    assert healthy_connections[0].commits == 2

    dead_conn = StatefulFakeConnection(
        execute_error=psycopg.OperationalError("idle connection lost")
    )
    fresh_conn = StatefulFakeConnection()
    pool = [dead_conn, fresh_conn]
    created = []

    def replace_factory():
        conn = pool[len(created)]
        created.append(conn)
        return conn

    repo_dead = BaseTaskRepository(
        "postgres://db/rag",
        connection_factory=replace_factory,
        clock=lambda: now[0],
    )

    # First transaction does not trigger SELECT 1 (no prior _last_used_at)
    with repo_dead._transaction() as first_conn:
        assert first_conn is dead_conn

    now[0] += 31.0
    with repo_dead._transaction() as second_conn:
        assert second_conn is fresh_conn

    assert len(created) == 2
    assert dead_conn.closed is True
    assert dead_conn.queries == [("SELECT 1", None)]
    assert fresh_conn.closed is False
    assert fresh_conn.commits == 1


def test_claim_payload_task_claims_queued_and_reclaims_processing():
    event = SimpleNamespace(
        task_id=TASK_ID, document_id=DOCUMENT_ID, tenant_id=TENANT_ID
    )
    for status, attempts, new_attempts in (
        ("queued", 0, 1),
        ("processing", 1, 2),
    ):
        cursor = FakeCursor(
            results=[(status, attempts, {"k": 1}), (new_attempts,)]
        )
        repo = BaseTaskRepository(
            "postgres://db/rag",
            connection_factory=lambda c=cursor: FakeConnection(c),
            max_attempts=3,
        )

        result = repo._claim_payload_task(event, "document.chunk")

        assert result == ClaimResult(True, False, new_attempts, {"k": 1})
        assert len(cursor.queries) == 2
        assert "t.task_type = %s" in cursor.queries[0][0]
        assert "document.chunk" in cursor.queries[0][1]
        assert "SET status = 'processing'" in cursor.queries[1][0]
        assert "status IN ('queued', 'processing')" in cursor.queries[1][0]


def test_claim_payload_task_marks_failed_at_max_attempts_from_queued_or_processing():
    event = SimpleNamespace(
        task_id=TASK_ID, document_id=DOCUMENT_ID, tenant_id=TENANT_ID
    )
    for status in ("queued", "processing"):
        cursor = FakeCursor(results=[(status, 3, {"k": 1})], rowcount=1)
        repo = BaseTaskRepository(
            "postgres://db/rag",
            connection_factory=lambda c=cursor: FakeConnection(c),
            max_attempts=3,
        )

        result = repo._claim_payload_task(event, "document.embed")

        assert result == ClaimResult(False, True, 3, {"k": 1})
        assert len(cursor.queries) == 2
        assert "SET status = 'failed'" in cursor.queries[1][0]
        assert "status IN (%s, %s)" in cursor.queries[1][0]
        assert cursor.queries[1][1][-2:] == ("queued", "processing")


def test_claim_payload_task_handles_missing_terminal_and_pending():
    event = SimpleNamespace(
        task_id=TASK_ID, document_id=DOCUMENT_ID, tenant_id=TENANT_ID
    )

    missing_cursor = FakeCursor(results=[None])
    missing_repo = BaseTaskRepository(
        "postgres://db/rag",
        connection_factory=lambda: FakeConnection(missing_cursor),
    )
    assert missing_repo._claim_payload_task(event, "document.chunk") == ClaimResult(
        False, False, 0, None
    )

    for status in ("completed", "failed"):
        terminal_cursor = FakeCursor(results=[(status, 2, {"k": 1})])
        terminal_repo = BaseTaskRepository(
            "postgres://db/rag",
            connection_factory=lambda: FakeConnection(terminal_cursor),
        )
        assert terminal_repo._claim_payload_task(
            event, "document.chunk"
        ) == ClaimResult(False, True, 2, {"k": 1})
        assert len(terminal_cursor.queries) == 1

    pending_cursor = FakeCursor(results=[("pending", 0, {"k": 1})])
    pending_repo = BaseTaskRepository(
        "postgres://db/rag",
        connection_factory=lambda: FakeConnection(pending_cursor),
    )
    assert pending_repo._claim_payload_task(
        event, "document.chunk"
    ) == ClaimResult(False, False, 0, {"k": 1})
    assert len(pending_cursor.queries) == 1
