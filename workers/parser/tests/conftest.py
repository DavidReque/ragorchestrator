from pathlib import Path
from uuid import uuid4

import pytest

from rag_worker_shared.testing import (
    seed_embedding_handoff,
    temporary_schema_connection,
)


MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[3] / "db" / "migrations"
)


@pytest.fixture
def database_connection():
    with temporary_schema_connection("parser_test", MIGRATIONS_DIR) as connection:
        yield connection


@pytest.fixture
def processing_fixture(database_connection):
    tenant_id = uuid4()
    document_id = uuid4()
    task_id = uuid4()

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
            (task_id, tenant_id, document_id, "document.parse", "pending"),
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
    with seed_embedding_handoff(
        database_connection, "Parser embedding tenant", "parser-embed"
    ) as fixture:
        yield fixture
