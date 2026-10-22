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
    migration = (MIGRATIONS_DIR / migration_name).read_text(encoding="utf-8")
    with connection.cursor() as cursor:
        cursor.execute(migration)


@pytest.fixture
def database_connection():
    connection = psycopg.connect(database_url())
    schema_name = f"search_test_{uuid4().hex}"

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
