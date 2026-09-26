import os
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql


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
    schema_name = f"parser_test_{uuid4().hex}"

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
