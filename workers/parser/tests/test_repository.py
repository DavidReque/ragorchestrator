from uuid import uuid4

import psycopg
import pytest

from app.config import ChunkingConfig
from app.event import ProcessEvent
from app.extractor import ExtractionResult, PageResult
from app.repository import ClaimResult, ProcessingRepository


CHUNKING = ChunkingConfig(size_chars=4000, overlap_chars=400, version="chars-v1")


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


def test_phase_3_schema_contains_chunk_results(database_connection):
    chunk_columns = table_columns(database_connection, "document_chunks")
    assert {
        "document_id",
        "chunk_index",
        "text_content",
        "page_start",
        "page_end",
        "char_start",
        "char_end",
        "content_hash",
        "chunker_version",
    } <= chunk_columns

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_constraintdef(oid) "
            "FROM pg_constraint "
            "WHERE conrelid = 'outbox_events'::regclass "
            "AND conname = 'outbox_events_event_type_check'"
        )
        assert "document.chunk" in cursor.fetchone()[0]


def test_task_type_unique_per_document(database_connection):
    tenant_id = uuid4()
    document_id = uuid4()
    with database_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO tenants (id, name, slug)
            VALUES (%s, %s, %s)
            """,
            (tenant_id, "Parser integration tenant", f"parser-{tenant_id}"),
        )
        cursor.execute(
            """
            INSERT INTO documents (
                id, tenant_id, original_filename, content_type, size_bytes,
                storage_path, status
            )
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            """,
            (
                document_id,
                tenant_id,
                "document.pdf",
                "application/pdf",
                1,
                f"/uploads/{document_id}.pdf",
                "pending",
            ),
        )
        cursor.execute(
            """
            INSERT INTO tasks (id, tenant_id, document_id, task_type, status)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (uuid4(), tenant_id, document_id, "document.parse", "pending"),
        )
    database_connection.commit()

    with pytest.raises(psycopg.errors.UniqueViolation):
        with database_connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO tasks (id, tenant_id, document_id, task_type, status)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (uuid4(), tenant_id, document_id, "document.parse", "pending"),
            )
    database_connection.rollback()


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

    def commit(self):
        self.committed = True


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
            ("processing", 1, event.storage_path, "application/pdf"),
            (2,),
        ]
    )
    connection = RecordingConnection(cursor)
    repository = ProcessingRepository(
        "unused", connection_factory=lambda: connection
    )

    result = repository.claim_task(event)

    assert result == ClaimResult(
        True, False, event.storage_path, 2, "application/pdf"
    )
    assert len(cursor.queries) == 2
    reclaim_query = cursor.queries[1][0]
    assert "attempts = attempts + 1" in reclaim_query
    assert "status = 'processing'" in reclaim_query
    assert connection.committed is True


def test_claim_task_reclaims_interrupted_processing_task_without_touching_document():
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
            ("processing", 1, event.storage_path, "application/pdf"),
            (2,),
        ]
    )
    connection = RecordingConnection(cursor)
    repository = ProcessingRepository(
        "unused", connection_factory=lambda: connection
    )

    result = repository.claim_task(event)

    assert result == ClaimResult(
        True, False, event.storage_path, 2, "application/pdf"
    )
    assert all("UPDATE documents" not in q for q, _ in cursor.queries)
    assert "status IN ('queued', 'processing')" in cursor.queries[1][0]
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
    cursor = RecordingCursor([("processing", 3, event.storage_path, "application/pdf")])
    connection = RecordingConnection(cursor)
    repository = ProcessingRepository(
        "unused", connection_factory=lambda: connection, max_attempts=3
    )

    result = repository.claim_task(event)

    assert result == ClaimResult(
        False, True, event.storage_path, 3, "application/pdf"
    )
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
    assert result.content_type == "application/pdf"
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
        False, True, queued_event.storage_path, 3, "application/pdf"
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
        False, False, queued_event.storage_path, 0, "application/pdf"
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

    assert result == result.__class__(False, False, None, 0)


def test_claim_task_returns_not_claimed_for_tenant_or_document_mismatch(
    repo, queued_event
):
    mismatch = queued_event.model_copy(update={"tenant_id": uuid4()})

    result = repo.claim_task(mismatch)

    assert result.claimed is False
    assert result.terminal is False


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
    assert result.attempts == 2
    assert result.storage_path == queued_event.storage_path
    assert result.content_type == "application/pdf"
    assert fetch_task(database_connection, queued_event.task_id)[0] == "processing"
    assert fetch_document(database_connection, queued_event.document_id)[0] == "processing"


def test_completed_task_is_idempotent(
    repo, database_connection, queued_event, extraction_result
):
    repo.claim_task(queued_event)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1", CHUNKING)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1", CHUNKING)

    assert count_document_pages(database_connection, queued_event.document_id) == len(
        extraction_result.pages
    )


def test_complete_task_creates_chunk_task_and_outbox_event(
    repo, database_connection, queued_event, extraction_result
):
    repo.claim_task(queued_event)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1", CHUNKING)

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, tenant_id, document_id, task_type, status, payload "
            "FROM tasks WHERE document_id = %s AND task_type = 'document.chunk'",
            (queued_event.document_id,),
        )
        chunk_tasks = cursor.fetchall()
    assert len(chunk_tasks) == 1
    chunk_task_id, tenant_id, document_id, task_type, status, payload = chunk_tasks[0]
    assert task_type == "document.chunk"
    assert status == "queued"
    assert tenant_id == queued_event.tenant_id
    assert document_id == queued_event.document_id
    assert payload["chunk_size_chars"] == 4000
    assert payload["chunk_overlap_chars"] == 400
    assert payload["chunker_version"] == "chars-v1"

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT task_id, event_type, payload, status FROM outbox_events "
            "WHERE task_id = %s AND event_type = 'document.chunk'",
            (chunk_task_id,),
        )
        events = cursor.fetchall()
    assert len(events) == 1
    event_task_id, event_type, event_payload, event_status = events[0]
    assert event_task_id == chunk_task_id
    assert event_type == "document.chunk"
    assert event_status == "pending"
    assert event_payload["task_id"] == str(chunk_task_id)
    assert event_payload["document_id"] == str(queued_event.document_id)
    assert event_payload["tenant_id"] == str(queued_event.tenant_id)


def test_complete_task_does_not_duplicate_chunk_handoff_on_retry(
    repo, database_connection, queued_event, extraction_result
):
    repo.claim_task(queued_event)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1", CHUNKING)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1", CHUNKING)

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, tenant_id, document_id, task_type, status, payload "
            "FROM tasks WHERE document_id = %s AND task_type = 'document.chunk'",
            (queued_event.document_id,),
        )
        chunk_tasks = cursor.fetchall()
    assert len(chunk_tasks) == 1
    chunk_task_id = chunk_tasks[0][0]

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT task_id, event_type, payload, status FROM outbox_events "
            "WHERE task_id = %s AND event_type = 'document.chunk'",
            (chunk_task_id,),
        )
        events = cursor.fetchall()
    assert len(events) == 1


def test_complete_task_sql_does_not_overwrite_documents_metadata():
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
            (uuid4(),),
        ]
    )
    connection = RecordingConnection(cursor)
    repository = ProcessingRepository("unused", connection_factory=lambda: connection)
    extraction = ExtractionResult(
        metadata={"title": "PDF Internal Title", "author": "PyMuPDF"},
        pages=(PageResult(1, "hello", {"char_count": 5}),),
    )

    repository.complete_task(event, extraction, "pymupdf-v1", CHUNKING)

    update_doc_sql, update_doc_params = next(
        (q, p) for q, p in cursor.queries if "UPDATE documents" in q
    )
    assert "metadata" not in update_doc_sql
    assert update_doc_params == (1, "pymupdf-v1", event.document_id)


def test_complete_task_preserves_uploaded_document_metadata(
    repo, database_connection, queued_event, extraction_result
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE documents SET metadata = %s::jsonb WHERE id = %s",
            ('{"department": "legal", "year": 2026}', queued_event.document_id),
        )
    database_connection.commit()

    repo.claim_task(queued_event)
    repo.complete_task(queued_event, extraction_result, "pymupdf-v1", CHUNKING)

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT metadata FROM documents WHERE id = %s",
            (queued_event.document_id,),
        )
        assert cursor.fetchone()[0] == {"department": "legal", "year": 2026}


def test_complete_task_rolls_back_page_inserts_on_failure(
    repo, database_connection, queued_event
):
    repo.claim_task(queued_event)
    result = ExtractionResult(
        metadata={},
        pages=(PageResult(1, "valid", {}), PageResult(1, "duplicate", {})),
    )

    with pytest.raises(psycopg.errors.UniqueViolation):
        repo.complete_task(queued_event, result, "pymupdf-v1", CHUNKING)

    assert count_document_pages(database_connection, queued_event.document_id) == 0
    assert fetch_task(database_connection, queued_event.task_id)[0] == "processing"
    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, tenant_id, document_id, task_type, status, payload "
            "FROM tasks WHERE document_id = %s AND task_type = 'document.chunk'",
            (queued_event.document_id,),
        )
        assert cursor.fetchall() == []
        cursor.execute(
            "SELECT task_id, event_type, payload, status FROM outbox_events "
            "WHERE event_type = 'document.chunk'"
        )
        chunk_events = [
            row
            for row in cursor.fetchall()
        ]
    # No chunk outbox rows may reference this document's chunk task; the
    # document has no chunk task so any chunk event would be orphaned.
    # Filter by document id inside payload when present.
    assert [
        row
        for row in chunk_events
        if row[2].get("document_id") == str(queued_event.document_id)
    ] == []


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


def test_embedding_handoff_has_completed_document_and_queued_task(
    database_connection, embedding_fixture
):
    document_id = embedding_fixture["document_id"]
    task_id = embedding_fixture["task_id"]
    event_id = embedding_fixture["event_id"]

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT status FROM documents WHERE id = %s",
            (document_id,),
        )
        assert cursor.fetchone()[0] == "completed"

        cursor.execute(
            "SELECT count(*) FROM document_chunks WHERE document_id = %s",
            (document_id,),
        )
        assert cursor.fetchone()[0] == 1

        cursor.execute(
            "SELECT task_type, status, payload FROM tasks WHERE id = %s",
            (task_id,),
        )
        task_type, status, payload = cursor.fetchone()
        assert task_type == "document.embed"
        assert status == "queued"
        assert payload == {
            "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
            "embedding_dimension": 384,
            "embedder_version": "sentence-transformers-v1",
        }

        cursor.execute(
            "SELECT event_type, status FROM outbox_events WHERE id = %s",
            (event_id,),
        )
        event_type, event_status = cursor.fetchone()
        assert event_type == "document.embed"
        assert event_status == "pending"
