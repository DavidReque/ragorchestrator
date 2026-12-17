import hashlib

import psycopg
import pytest

from app.config import EmbeddingConfig
from app.event import EmbedEvent
from app.provider import EmbeddedChunk
from app.repository import EmbeddingRepository


EMBEDDING = EmbeddingConfig(
    model_name="sentence-transformers/all-MiniLM-L6-v2",
    dimensions=384,
    version="sentence-transformers-v1",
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

    repository = EmbeddingRepository(
        database_connection.info.dsn,
        connection_factory=connect,
    )
    yield repository
    repository.close()


@pytest.fixture
def embed_event(embedding_fixture):
    return EmbedEvent(
        event_type="document.embed",
        version=1,
        task_id=embedding_fixture["task_id"],
        document_id=embedding_fixture["document_id"],
        tenant_id=embedding_fixture["tenant_id"],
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


def count_embeddings(connection, document_id):
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT count(*) FROM document_embeddings WHERE document_id = %s",
            (document_id,),
        )
        return cursor.fetchone()[0]


def make_embedded_chunk(index, dimension=384, content_hash=None):
    return EmbeddedChunk(
        chunk_index=index,
        content_hash=content_hash or hashlib.sha256(
            f"chunk {index}".encode()
        ).hexdigest(),
        vector=tuple(0.5 for _ in range(dimension)),
    )


def test_claim_task_marks_processing_and_increments_attempts(
    repo, database_connection, embed_event
):
    result = repo.claim_task(embed_event)

    assert result.claimed is True
    assert result.terminal is False
    assert result.attempts == 1
    assert result.payload == {
        "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
        "embedding_dimension": 384,
        "embedder_version": "sentence-transformers-v1",
    }
    status, attempts, _ = fetch_task(database_connection, embed_event.task_id)
    assert status == "processing"
    assert attempts == 1
    assert fetch_document(database_connection, embed_event.document_id)[0] == (
        "completed"
    )


def test_processing_task_is_reclaimed(
    repo, database_connection, embed_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'processing', attempts = 1 "
            "WHERE id = %s",
            (embed_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(embed_event)

    assert result.claimed is True
    assert result.terminal is False
    assert result.attempts == 2
    status, attempts, _ = fetch_task(database_connection, embed_event.task_id)
    assert status == "processing"
    assert attempts == 2


def test_queued_task_at_max_attempts_is_marked_failed(
    repo, database_connection, embed_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'queued', attempts = 3 WHERE id = %s",
            (embed_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(embed_event)

    assert result.claimed is False
    assert result.terminal is True
    assert result.attempts == 3
    status, attempts, error_message = fetch_task(
        database_connection, embed_event.task_id
    )
    assert status == "failed"
    assert attempts == 3
    assert error_message is not None


def test_terminal_task_is_acknowledgeable(
    repo, database_connection, embed_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "UPDATE tasks SET status = 'completed' WHERE id = %s",
            (embed_event.task_id,),
        )
    database_connection.commit()

    result = repo.claim_task(embed_event)

    assert result.claimed is False
    assert result.terminal is True
    assert count_embeddings(database_connection, embed_event.document_id) == 0


def test_fetch_chunks_returns_ordered_inputs(
    repo, database_connection, embed_event
):
    with database_connection.cursor() as cursor:
        cursor.execute(
            "DELETE FROM document_chunks WHERE document_id = %s",
            (embed_event.document_id,),
        )
        for index, text in ((2, "third"), (0, "first"), (1, "second")):
            cursor.execute(
                """
                INSERT INTO document_chunks (
                    document_id, chunk_index, text_content,
                    page_start, page_end, char_start, char_end,
                    content_hash, chunker_version
                )
                VALUES (%s, %s, %s, 1, 1, 0, 10, %s, 'chars-v1')
                """,
                (
                    embed_event.document_id,
                    index,
                    text,
                    hashlib.sha256(text.encode()).hexdigest(),
                ),
            )
    database_connection.commit()

    chunks = repo.fetch_chunks(embed_event)

    assert [c.chunk_index for c in chunks] == [0, 1, 2]
    assert [c.text_content for c in chunks] == ["first", "second", "third"]
    assert chunks[0].content_hash == hashlib.sha256(b"first").hexdigest()


def test_complete_task_replaces_embeddings_and_marks_completed(
    repo, database_connection, embed_event
):
    repo.claim_task(embed_event)
    embeddings = (
        make_embedded_chunk(0),
        make_embedded_chunk(1),
    )

    repo.complete_task(embed_event, embeddings, EMBEDDING)

    assert count_embeddings(database_connection, embed_event.document_id) == 2
    with database_connection.cursor() as cursor:
        cursor.execute(
            "SELECT chunk_index, model_name, embedder_version "
            "FROM document_embeddings WHERE document_id = %s "
            "ORDER BY chunk_index",
            (embed_event.document_id,),
        )
        rows = cursor.fetchall()
    assert rows == [
        (0, EMBEDDING.model_name, EMBEDDING.version),
        (1, EMBEDDING.model_name, EMBEDDING.version),
    ]
    assert fetch_task(database_connection, embed_event.task_id)[0] == (
        "completed"
    )


def test_complete_task_rolls_back_on_dimension_or_insert_failure(
    repo, database_connection, embed_event
):
    repo.claim_task(embed_event)
    good = make_embedded_chunk(0)
    bad = make_embedded_chunk(1, dimension=128)

    with pytest.raises(Exception):
        repo.complete_task(embed_event, (good, bad), EMBEDDING)

    assert count_embeddings(database_connection, embed_event.document_id) == 0
    assert fetch_task(database_connection, embed_event.task_id)[0] == (
        "processing"
    )


def test_complete_task_is_idempotent(
    repo, database_connection, embed_event
):
    repo.claim_task(embed_event)
    embeddings = (make_embedded_chunk(0), make_embedded_chunk(1))
    repo.complete_task(embed_event, embeddings, EMBEDDING)
    repo.complete_task(embed_event, embeddings, EMBEDDING)

    assert count_embeddings(database_connection, embed_event.document_id) == 2
    assert fetch_task(database_connection, embed_event.task_id)[0] == (
        "completed"
    )


def test_fail_task_bounds_error_to_1024_code_points(
    repo, database_connection, embed_event
):
    repo.claim_task(embed_event)
    message = "é" * 1100

    repo.fail_task(embed_event, message)

    status, _, error_message = fetch_task(
        database_connection, embed_event.task_id
    )
    assert status == "failed"
    assert error_message == message[:1024]
    assert len(error_message) == 1024
    assert fetch_document(database_connection, embed_event.document_id)[0] == (
        "completed"
    )


def test_retry_or_fail_requeues_below_limit(
    repo, database_connection, embed_event
):
    repo.claim_task(embed_event)

    assert repo.retry_or_fail(embed_event, "temporary failure", 3) is True

    status, attempts, _ = fetch_task(
        database_connection, embed_event.task_id
    )
    assert status == "queued"
    assert attempts == 1


def test_retry_or_fail_marks_failed_at_limit(
    repo, database_connection, embed_event
):
    repo.claim_task(embed_event)

    assert repo.retry_or_fail(embed_event, "permanent failure", 1) is False

    assert fetch_task(database_connection, embed_event.task_id)[0] == (
        "failed"
    )
