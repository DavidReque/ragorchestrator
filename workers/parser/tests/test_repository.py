from uuid import uuid4

import psycopg
import pytest

from app.event import ProcessEvent
from app.extractor import ExtractionResult, PageResult
from app.repository import ClaimResult, ProcessingRepository


def table_columns(connection, table_name: str) -> set[str]:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = %s
            """,
            (table_name,),
        )
        return {row[0] for row in cursor.fetchall()}


def test_phase_2_schema_contains_page_results(database_connection):
    document_columns = table_columns(database_connection, "documents")
    page_columns = table_columns(database_connection, "document_pages")

    assert {"parser_version", "page_count", "metadata", "processed_at"} <= (
        document_columns
    )
    assert {"document_id", "page_number", "text_content", "metadata"} <= (
        page_columns
    )


@pytest.fixture
def repo(database_connection):
    with database_connection.cursor() as cursor:
        cursor.execute("SELECT current_schema()")
        schema_name = cursor.fetchone()[0]

    def connect():
        connection = psycopg.connect(database_connection.info.dsn)
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT set_config('search_path', %s, false)",
                (f'"{schema_name}", public',),
            )
        connection.commit()
        return connection

    repository = ProcessingRepository(
        database_connection.info.dsn,
        connection_factory=connect,
    )
    yield repository
    repository.close()


@pytest.fixture
def queued_event(database_connection, processing_fixture):
    fixture = processing_fixture
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'queued' WHERE id = %s",
            (fixture["task_id"],),
        )
        cursor.execute(
            "UPDATE documents SET status = 'pending' WHERE id = %s",
            (fixture["document_id"],),
        )
        cursor.execute(
            "SELECT storage_path FROM documents WHERE id = %s",
            (fixture["document_id"],),
        )
        storage_path = cursor.fetchone()[0]
    database_connection.commit()
    return ProcessEvent(
        event_type="document.process",
        version=1,
        task_id=fixture["task_id"],
        document_id=fixture["document_id"],
        tenant_id=fixture["tenant_id"],
        storage_path=storage_path,
    )


@pytest.fixture
def extraction_result():
    return ExtractionResult(
        metadata={"title": "Example", "nested": {"source": "test"}},
        pages=(
            PageResult(1, "first page", {"char_count": 10}),
            PageResult(2, "second page", {"char_count": 11}),
        ),
    )


def fetch_task(connection, task_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT status, attempts, error_message FROM tasks WHERE id = %s",
            (task_id,),
        )
        return cursor.fetchone()


def fetch_document(connection, document_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT status, error_message FROM documents WHERE id = %s",
            (document_id,),
        )
        return cursor.fetchone()


def count_document_pages(connection, document_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM document_pages WHERE document_id = %s",
            (document_id,),
        )
        return cursor.fetchone()[0]


class RecordingCursor:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.queries = []
        self.rowcount = 1

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, parameters):
        self.queries.append((query, parameters))

    def fetchone(self):
        return next(self.rows)


class RecordingConnection:
    def __init__(self, cursor):
        self.cursor_value = cursor
        self.committed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.committed = exc_type is None
        return False

    def cursor(self):
        return self.cursor_value


def test_claim_task_reclaims_processing_task_in_transaction():
    event = ProcessEvent(
        event_type="document.process",
        version=1,
        task_id=uuid4(),
        document_id=uuid4(),
        tenant_id=uuid4(),
        storage_path="/uploads/document.pdf",
    )
    cursor = RecordingCursor(
        [
            ("processing", 1, event.storage_path),
            (2,),
        ]
    )
    connection = RecordingConnection(cursor)
    repository = ProcessingRepository(
        "unused", connection_factory=lambda: connection
    )

    result = repository.claim_task(event)

    assert result == ClaimResult(True, False, False, event.storage_path, 2)
    assert len(cursor.queries) == 2
    reclaim_query = cursor.queries[1][0]
    assert "attempts = attempts + 1" in reclaim_query
    assert "status = 'processing'" in reclaim_query
    assert connection.committed is True


def test_claim_task_marks_processing_task_failed_at_attempt_limit():
    event = ProcessEvent(
        event_type="document.process",
        version=1,
        task_id=uuid4(),
        document_id=uuid4(),
        tenant_id=uuid4(),
        storage_path="/uploads/document.pdf",
    )
    cursor = RecordingCursor([("processing", 3, event.storage_path)])
    connection = RecordingConnection(cursor)
    repository = ProcessingRepository(
        "unused", connection_factory=lambda: connection, max_attempts=3
    )

    result = repository.claim_task(event)

    assert result == ClaimResult(False, True, False, event.storage_path, 3)
    assert len(cursor.queries) == 3
    assert "SET status = 'failed'" in cursor.queries[1][0]
    assert "SET status = 'failed'" in cursor.queries[2][0]
    assert connection.committed is True


def test_claim_task_increments_attempts_and_marks_processing(
    repo, database_connection, queued_event
):
    result = repo.claim_task(queued_event)

    assert result.claimed is True
    assert result.attempts == 1
    assert result.storage_path == queued_event.storage_path
    assert fetch_task(database_connection, queued_event.task_id)[0] == "processing"
    assert fetch_document(database_connection, queued_event.document_id)[0] == "processing"


def test_claim_task_marks_queued_task_failed_at_attempt_limit(
    repo, database_connection, queued_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET attempts = 3 WHERE id = %s",
            (queued_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(queued_event)

    assert result == ClaimResult(
        False, True, False, queued_event.storage_path, 3
    )
    assert fetch_task(database_connection, queued_event.task_id)[0] == "failed"
    assert fetch_document(database_connection, queued_event.document_id)[0] == "failed"


def test_claim_task_returns_path_for_pending_task(
    repo, database_connection, queued_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'pending' WHERE id = %s",
            (queued_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(queued_event)

    assert result == ClaimResult(
        False, False, False, queued_event.storage_path, 0
    )
    assert fetch_task(database_connection, queued_event.task_id)[0] == "pending"


def test_claim_task_returns_not_claimed_for_missing_task(repo):
    event = ProcessEvent(
        event_type="document.process",
        version=1,
        task_id=uuid4(),
        document_id=uuid4(),
        tenant_id=uuid4(),
        storage_path="/missing.pdf",
    )

    result = repo.claim_task(event)

    assert result == result.__class__(False, False, False, None, 0)


def test_claim_task_returns_not_claimed_for_tenant_or_document_mismatch(
    repo, queued_event
):
    mismatch = queued_event.model_copy(update={"tenant_id": uuid4()})

    result = repo.claim_task(mismatch)

    assert result.claimed is False
    assert result.terminal is False
    assert result.in_progress is False


def test_claim_task_reclaims_processing_task(
    repo, database_connection, queued_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'processing', attempts = 1 WHERE id = %s",
            (queued_event.task_id,),
        )
        cursor.execute(
            "UPDATE documents SET status = 'processing' WHERE id = %s",
            (queued_event.document_id,),
        )
    database_connection.commit()

    result = repo.claim_task(queued_event)

    assert result.claimed is True
    assert result.in_progress is False
    assert result.attempts == 2
    assert result.storage_path == queued_event.storage_path
    assert fetch_task(database_connection, queued_event.task_id)[0] == "processing"
    assert fetch_document(database_connection, queued_event.document_id)[0] == "processing"


def test_completed_task_is_idempotent(
    repo, database_connection, queued_event, extraction_result
):
    repo.claim_task(queued_event)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1")
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1")

    assert count_document_pages(database_connection, queued_event.document_id) == len(
        extraction_result.pages
    )


def test_complete_task_rolls_back_page_inserts_on_failure(
    repo, database_connection, queued_event
):
    repo.claim_task(queued_event)
    result = ExtractionResult(
        metadata={},
        pages=(PageResult(1, "valid", {}), PageResult(1, "duplicate", {})),
    )

    with pytest.raises(psycopg.errors.UniqueViolation):
        repo.complete_task(queued_event, result, "pymupdf-v1")

    assert count_document_pages(database_connection, queued_event.document_id) == 0
    assert fetch_task(database_connection, queued_event.task_id)[0] == "processing"


def test_fail_task_truncates_error_to_1024_code_points(
    repo, database_connection, queued_event
):
    repo.claim_task(queued_event)
    message = "é" * 1100

    repo.fail_task(queued_event, message)

    task = fetch_task(database_connection, queued_event.task_id)
    document = fetch_document(database_connection, queued_event.document_id)
    assert task[0] == "failed"
    assert document[0] == "failed"
    assert task[2] == message[:1024]
    assert document[1] == message[:1024]


def test_retry_or_fail_requeues_below_attempt_limit(
    repo, database_connection, queued_event
):
    repo.claim_task(queued_event)

    assert repo.retry_or_fail(queued_event, "temporary failure", 3) is True

    assert fetch_task(database_connection, queued_event.task_id)[:2] == ("queued", 1)
    assert fetch_document(database_connection, queued_event.document_id)[0] == "processing"


def test_retry_or_fail_marks_final_attempt_failed(
    repo, database_connection, queued_event
):
    repo.claim_task(queued_event)

    assert repo.retry_or_fail(queued_event, "permanent failure", 1) is False

    assert fetch_task(database_connection, queued_event.task_id)[0] == "failed"
    assert fetch_document(database_connection, queued_event.document_id)[0] == "failed"
