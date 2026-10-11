import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Json


MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[3] / "db" / "migrations"
)


def database_url() -> str:
    value = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not value:
        pytest.fail("TEST_DATABASE_URL or DATABASE_URL must be set")
    return value


def apply_migration(connection, migration_name: str) -> None:
    migration = (MIGRATIONS_DIR / migration_name).read_text()
    with connection.cursor() as cursor:
        cursor.execute(migration)


@pytest.fixture
def database_connection():
    connection = psycopg.connect(database_url())
    schema_name = f"chunker_test_{uuid4().hex}"

    try:
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema_name))
            )
            cursor.execute(
                sql.SQL("SET search_path TO {}, public").format(
                    sql.Identifier(schema_name)
                )
            )
        for migration_name in (
            "000001_init.up.sql",
            "000002_outbox.up.sql",
            "000003_document_processing.up.sql",
            "000004_document_chunking.up.sql",
            "000005_embedding.up.sql",
        ):
            apply_migration(connection, migration_name)
        connection.commit()
        yield connection
    finally:
        connection.rollback()
        with connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema_name)
                )
            )
        connection.commit()
        connection.close()


@pytest.fixture
def chunking_fixture(database_connection):
    tenant_id = uuid4()
    document_id = uuid4()
    task_id = uuid4()

    with database_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO tenants (id, name, slug)
            VALUES (%s, %s, %s)
            """,
            (tenant_id, "Chunker integration tenant", f"chunker-{tenant_id}"),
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
        cursor.execute(
            """
            INSERT INTO tasks (
                id, tenant_id, document_id, task_type, status,
                attempts, queued_at, payload
            )
            VALUES (%s, %s, %s, 'document.chunk', 'queued', 0, NOW(), %s)
            """,
            (
                task_id,
                tenant_id,
                document_id,
                Json(
                    {
                        "chunk_size_chars": 4000,
                        "chunk_overlap_chars": 400,
                        "chunker_version": "chars-v1",
                    }
                ),
            ),
        )
        for page_number, text_content in (
            (1, "first page content"),
            (2, "second page content"),
            (3, "third page content"),
        ):
            cursor.execute(
                """
                INSERT INTO document_pages (
                    document_id, page_number, text_content, metadata
                )
                VALUES (%s, %s, %s, %s)
                """,
                (document_id, page_number, text_content, Json({})),
            )
    database_connection.commit()

    try:
        yield {
            "tenant_id": tenant_id,
            "document_id": document_id,
            "task_id": task_id,
        }
    finally:
        with database_connection.cursor() as cursor:
            cursor.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
        database_connection.commit()


@pytest.fixture
def embedding_fixture(database_connection):
    tenant_id = uuid4()
    document_id = uuid4()
    task_id = uuid4()
    event_id = uuid4()

    with database_connection.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO tenants (id, name, slug)
            VALUES (%s, %s, %s)
            """,
            (
                tenant_id,
                "Chunker embedding tenant",
                f"chunker-embed-{tenant_id}",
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
                0,
                "embedding handoff chunk",
                1,
                1,
                0,
                10,
                "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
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
        cursor.execute(
            """
            INSERT INTO outbox_events (id, task_id, event_type, payload, status)
            VALUES (%s, %s, 'document.embed', %s, 'pending')
            """,
            (
                event_id,
                task_id,
                Json(
                    {
                        "task_id": str(task_id),
                        "document_id": str(document_id),
                        "tenant_id": str(tenant_id),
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
            "event_id": event_id,
        }
    finally:
        with database_connection.cursor() as cursor:
            cursor.execute("DELETE FROM tenants WHERE id = %s", (tenant_id,))
        database_connection.commit()
