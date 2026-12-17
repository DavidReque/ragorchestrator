import hashlib
from pathlib import Path
from uuid import uuid4

from psycopg.types.json import Json
import pytest

from rag_worker_shared.testing import temporary_schema_connection


MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[3] / "db" / "migrations"
)


@pytest.fixture
def database_connection():
    with temporary_schema_connection("embedder_test", MIGRATIONS_DIR) as connection:
        yield connection


@pytest.fixture
def embedding_fixture(database_connection):
    tenant_id = uuid4()
    document_id = uuid4()
    task_id = uuid4()

    chunk_texts = ("first chunk text", "second chunk text")
    chunk_hashes = [
        hashlib.sha256(text.encode("utf-8")).hexdigest()
        for text in chunk_texts
    ]

    with database_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO tenants (id, name, slug)
            VALUES (%s, %s, %s)
            """,
            (
                tenant_id,
                "Embedder integration tenant",
                f"embedder-{tenant_id}",
            ),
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
                "completed",
            ),
        )
        for index, (text, content_hash) in enumerate(
            zip(chunk_texts, chunk_hashes)
        ):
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
                    document_id,
                    index,
                    text,
                    1,
                    1,
                    index * 10,
                    index * 10 + 10,
                    content_hash,
                    "chars-v1",
                ),
            )
        cursor.execute(
            """
            INSERT INTO tasks (
                id, tenant_id, document_id, task_type, status,
                attempts, queued_at, payload
            )
            VALUES (%s, %s, %s, 'document.embed', 'queued', 0, NOW(), %s)
            """,
            (
                task_id,
                tenant_id,
                document_id,
                Json(
                    {
                        "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
                        "embedding_dimension": 384,
                        "embedder_version": "sentence-transformers-v1",
                    }
                ),
            ),
        )
    database_connection.commit()

    try:
        yield {
            "tenant_id": tenant_id,
            "document_id": document_id,
            "task_id": task_id,
            "chunk_hashes": chunk_hashes,
        }
    finally:
        with database_connection.cursor() as cursor:
            cursor.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
        database_connection.commit()
