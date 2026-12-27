import hashlib
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Json

from app.chunker import ChunkResult
from app.config import EmbeddingConfig
from app.event import ChunkEvent
from app.repository import ChunkingRepository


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

    repository = ChunkingRepository(
        database_connection.info.dsn,
        connection_factory=connect,
    )
    yield repository
    repository.close()


@pytest.fixture
def chunk_event(chunking_fixture):
    return ChunkEvent(
        event_type="document.chunk",
        version=1,
        task_id=chunking_fixture["task_id"],
        document_id=chunking_fixture["document_id"],
        tenant_id=chunking_fixture["tenant_id"],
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
            "SELECT status FROM documents WHERE id = %s",
            (document_id,),
        )
        return cursor.fetchone()


def count_chunks(connection, document_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM document_chunks WHERE document_id = %s",
            (document_id,),
        )
        return cursor.fetchone()[0]


def make_chunk(index, text="chunk text", version="chars-v1"):
    return ChunkResult(
        chunk_index=index,
        text_content=text,
        page_start=1,
        page_end=1,
        char_start=index * 10,
        char_end=index * 10 + 10,
        content_hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
        chunker_version=version,
    )


EMBEDDING = EmbeddingConfig(
    model_name="sentence-transformers/all-MiniLM-L6-v2",
    dimensions=384,
    version="sentence-transformers-v1",
)


def test_claim_task_marks_processing_and_increments_attempts(
    repo, database_connection, chunk_event
):
    result = repo.claim_task(chunk_event)

    assert result.claimed is True
    assert result.terminal is False
    assert result.attempts == 1
    assert result.payload == {
        "chunk_size_chars": 4000,
        "chunk_overlap_chars": 400,
        "chunker_version": "chars-v1",
    }
    status, attempts, _ = fetch_task(database_connection, chunk_event.task_id)
    assert status == "processing"
    assert attempts == 1
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )


def test_processing_task_is_reclaimed(
    repo, database_connection, chunk_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'processing', attempts = 1 WHERE id = %s",
            (chunk_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(chunk_event)

    assert result.claimed is True
    assert result.terminal is False
    assert result.attempts == 2
    status, attempts, _ = fetch_task(database_connection, chunk_event.task_id)
    assert status == "processing"
    assert attempts == 2


def test_queued_task_at_max_attempts_is_marked_failed(
    repo, database_connection, chunk_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'queued', attempts = 3 WHERE id = %s",
            (chunk_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(chunk_event)

    assert result.claimed is False
    assert result.terminal is True
    assert result.attempts == 3
    status, attempts, error_message = fetch_task(
        database_connection, chunk_event.task_id
    )
    assert status == "failed"
    assert attempts == 3
    assert error_message is not None


def test_completed_task_is_terminal(repo, database_connection, chunk_event):
    repo.claim_task(chunk_event)
    repo.complete_task(chunk_event, (make_chunk(0),), EMBEDDING)

    result = repo.claim_task(chunk_event)

    assert result.claimed is False
    assert result.terminal is True
    assert count_chunks(database_connection, chunk_event.document_id) == 1
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_fetch_pages_returns_page_order(
    repo, database_connection, chunk_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM document_pages WHERE document_id = %s",
            (chunk_event.document_id,),
        )
        for page_number, text_content, metadata in (
            (3, "third", {"unit_type": "sheet", "unit_label": "Q3"}),
            (1, "first", {"unit_type": "sheet", "unit_label": "Q1"}),
            (2, "second", {"unit_type": "sheet", "unit_label": "Q2"}),
        ):
            cursor.execute(
                """
                INSERT INTO document_pages (
                    document_id, page_number, text_content, metadata
                )
                VALUES (%s, %s, %s, %s)
                """,
                (
                    chunk_event.document_id,
                    page_number,
                    text_content,
                    Json(metadata),
                ),
            )
    database_connection.commit()

    pages = repo.fetch_pages(chunk_event)

    assert [page.page_number for page in pages] == [1, 2, 3]
    assert [page.text_content for page in pages] == [
        "first",
        "second",
        "third",
    ]
    assert [page.metadata for page in pages] == [
        {"unit_type": "sheet", "unit_label": "Q1"},
        {"unit_type": "sheet", "unit_label": "Q2"},
        {"unit_type": "sheet", "unit_label": "Q3"},
    ]
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_complete_task_replaces_chunks_and_marks_completed(
    repo, database_connection, chunk_event
):
    repo.claim_task(chunk_event)
    with database_connection.cursor() as cursor:
        stale = make_chunk(0, text="stale chunk")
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
                chunk_event.document_id,
                stale.chunk_index,
                stale.text_content,
                stale.page_start,
                stale.page_end,
                stale.char_start,
                stale.char_end,
                stale.content_hash,
                stale.chunker_version,
            ),
        )
    database_connection.commit()
    assert count_chunks(database_connection, chunk_event.document_id) == 1

    fresh = (make_chunk(0, text="fresh one"), make_chunk(1, text="fresh two"))
    repo.complete_task(chunk_event, fresh, EMBEDDING)

    assert count_chunks(database_connection, chunk_event.document_id) == 2
    with database_connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT chunk_index, text_content
            FROM document_chunks
            WHERE document_id = %s
            ORDER BY chunk_index
            """,
            (chunk_event.document_id,),
        )
        rows = cursor.fetchall()
    assert rows == [(0, "fresh one"), (1, "fresh two")]
    assert fetch_task(database_connection, chunk_event.task_id)[0] == (
        "completed"
    )
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_complete_task_rolls_back_on_duplicate_chunk_index(
    repo, database_connection, chunk_event
):
    repo.claim_task(chunk_event)
    with database_connection.cursor() as cursor:
        existing = make_chunk(0, text="existing chunk")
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
                chunk_event.document_id,
                existing.chunk_index,
                existing.text_content,
                existing.page_start,
                existing.page_end,
                existing.char_start,
                existing.char_end,
                existing.content_hash,
                existing.chunker_version,
            ),
        )
    database_connection.commit()

    duplicate = (
        make_chunk(0, text="first duplicate"),
        make_chunk(0, text="second duplicate"),
    )
    with pytest.raises(psycopg.errors.UniqueViolation):
        repo.complete_task(chunk_event, duplicate, EMBEDDING)

    assert count_chunks(database_connection, chunk_event.document_id) == 1
    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT text_content FROM document_chunks WHERE document_id = %s",
            (chunk_event.document_id,),
        )
        assert cursor.fetchone()[0] == "existing chunk"
    assert fetch_task(database_connection, chunk_event.task_id)[0] == (
        "processing"
    )
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_fail_task_bounds_error_to_1024_code_points(
    repo, database_connection, chunk_event
):
    repo.claim_task(chunk_event)
    message = "é" * 1100

    repo.fail_task(chunk_event, message)

    status, _, error_message = fetch_task(
        database_connection, chunk_event.task_id
    )
    assert status == "failed"
    assert error_message == message[:1024]
    assert len(error_message) == 1024
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_retry_or_fail_requeues_below_limit(
    repo, database_connection, chunk_event
):
    repo.claim_task(chunk_event)

    assert repo.retry_or_fail(chunk_event, "temporary failure", 3) is True

    status, attempts, _ = fetch_task(database_connection, chunk_event.task_id)
    assert status == "queued"
    assert attempts == 1
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_retry_or_fail_marks_failed_at_limit(
    repo, database_connection, chunk_event
):
    repo.claim_task(chunk_event)

    assert repo.retry_or_fail(chunk_event, "permanent failure", 1) is False

    assert fetch_task(database_connection, chunk_event.task_id)[0] == (
        "failed"
    )
    assert fetch_document(database_connection, chunk_event.document_id)[0] == (
        "completed"
    )



def test_phase_4_schema_contains_vector_embeddings(database_connection):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT 1 FROM pg_extension WHERE extname = 'vector'"
        )
        assert cursor.fetchone() == (1,)

        cursor.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'document_embeddings'
            """
        )
        assert {
            "document_id",
            "chunk_index",
            "embedding",
            "content_hash",
            "model_name",
            "embedder_version",
        } <= {row[0] for row in cursor.fetchall()}

        cursor.execute(
            """
            SELECT format_type(a.atttypid, a.atttypmod)
            FROM pg_attribute AS a
            JOIN pg_class AS c ON c.oid = a.attrelid
            WHERE c.relname = 'document_embeddings'
              AND a.attname = 'embedding'
            """
        )
        assert cursor.fetchone()[0] == "vector(384)"


def test_phase_4_schema_outbox_accepts_embed(database_connection):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_get_constraintdef(oid) "
            "FROM pg_constraint "
            "WHERE conrelid = 'outbox_events'::regclass "
            "AND conname = 'outbox_events_event_type_check'"
        )
        assert "document.embed" in cursor.fetchone()[0]


def test_embedding_foreign_key_requires_chunk(database_connection):
    document_id = uuid4()
    embedding_literal = "[" + ",".join(["0"] * 384) + "]"
    with pytest.raises(psycopg.errors.ForeignKeyViolation):
        with database_connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO document_embeddings (
                    document_id, chunk_index, embedding,
                    content_hash, model_name, embedder_version
                )
                VALUES (%s, %s, %s::vector, %s, %s, %s)
                """,
                (
                    document_id,
                    0,
                    embedding_literal,
                    "a" * 64,
                    "sentence-transformers/all-MiniLM-L6-v2",
                    "sentence-transformers-v1",
                ),
            )
    database_connection.rollback()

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


def test_complete_task_creates_single_embed_handoff_on_retry(
    repo, database_connection, chunk_event
):
    repo.claim_task(chunk_event)
    embedding = EMBEDDING
    chunks = (make_chunk(0),)

    repo.complete_task(chunk_event, chunks, embedding)
    repo.complete_task(chunk_event, chunks, embedding)

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT id, task_type, status, payload FROM tasks "
            "WHERE document_id = %s AND task_type = 'document.embed'",
            (chunk_event.document_id,),
        )
        embed_tasks = cursor.fetchall()
    assert len(embed_tasks) == 1
    embed_task_id, task_type, status, payload = embed_tasks[0]
    assert task_type == "document.embed"
    assert status == "queued"
    assert payload == embedding.as_payload()

    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT task_id, event_type, status FROM outbox_events "
            "WHERE task_id = %s AND event_type = 'document.embed'",
            (embed_task_id,),
        )
        events = cursor.fetchall()
    assert len(events) == 1
    assert events[0][0] == embed_task_id
    assert events[0][1] == "document.embed"
    assert events[0][2] == "pending"
