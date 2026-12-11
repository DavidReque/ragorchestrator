import hashlib
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql


MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[3] / "db" / "migrations"
)

BASE_MIGRATIONS = (
    "000001_init.up.sql",
    "000002_outbox.up.sql",
    "000003_document_processing.up.sql",
    "000004_document_chunking.up.sql",
    "000005_embedding.up.sql",
)

SEARCH_MIGRATIONS = BASE_MIGRATIONS + (
    "000006_search.up.sql",
    "000010_hybrid_search.up.sql",
    "000011_document_metadata.up.sql",
)

EMBEDDING_DIMENSIONS = 384
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
EMBEDDING_VERSION = "sentence-transformers-v1"


def database_url() -> str:
    value = os.getenv("TEST_DATABASE_URL") or os.getenv("DATABASE_URL")
    if not value:
        pytest.fail("TEST_DATABASE_URL or DATABASE_URL must be set")
    return value


def apply_migration(connection, migration_name: str) -> None:
    migration = (MIGRATIONS_DIR / migration_name).read_text(encoding="utf-8")
    with connection.cursor() as cursor:
        cursor.execute(migration)


def scoped_connect(schema: str) -> psycopg.Connection:
    return psycopg.connect(
        database_url(), options=f"-c search_path={schema},public"
    )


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
        for migration_name in BASE_MIGRATIONS:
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


def vector_literal(*entries: tuple[int, float]) -> str:
    values = [0.0] * EMBEDDING_DIMENSIONS
    for index, value in entries:
        values[index] = value
    return "[" + ",".join(repr(value) for value in values) + "]"


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def insert_tenant(cursor, is_active: bool) -> UUID:
    tenant_id = uuid4()
    cursor.execute(
        """
        INSERT INTO tenants (id, name, slug, is_active)
        VALUES (%s, %s, %s, %s)
        """,
        (tenant_id, "Search tenant", f"search-{tenant_id}", is_active),
    )
    return tenant_id


def insert_document(
    cursor,
    tenant_id: UUID,
    filename: str,
    metadata: dict | None = None,
) -> UUID:
    document_id = uuid4()
    import json

    cursor.execute(
        """
        INSERT INTO documents (
            id, tenant_id, original_filename, content_type, size_bytes,
            storage_path, status, metadata
        )
        VALUES (%s, %s, %s, 'application/pdf', 1, %s, 'completed', %s::jsonb)
        """,
        (
            document_id,
            tenant_id,
            filename,
            f"/uploads/{document_id}.pdf",
            json.dumps(metadata or {}),
        ),
    )
    return document_id


def insert_embed_task(cursor, tenant_id: UUID, document_id: UUID, status: str) -> None:
    cursor.execute(
        """
        INSERT INTO tasks (id, tenant_id, document_id, task_type, status)
        VALUES (%s, %s, %s, 'document.embed', %s)
        """,
        (uuid4(), tenant_id, document_id, status),
    )


def insert_chunk(
    cursor,
    document_id: UUID,
    chunk_index: int,
    text: str,
    embedding: str,
    model_name: str = EMBEDDING_MODEL,
    embedder_version: str = EMBEDDING_VERSION,
    page_start: int = 1,
    page_end: int = 1,
) -> None:
    cursor.execute(
        """
        INSERT INTO document_chunks (
            document_id, chunk_index, text_content, page_start, page_end,
            char_start, char_end, content_hash, chunker_version
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'chars-v1')
        """,
        (
            document_id,
            chunk_index,
            text,
            page_start,
            page_end,
            chunk_index * 10,
            chunk_index * 10 + 10,
            content_hash(text),
        ),
    )
    cursor.execute(
        """
        INSERT INTO document_embeddings (
            document_id, chunk_index, embedding, content_hash,
            model_name, embedder_version
        )
        VALUES (%s, %s, %s::vector, %s, %s, %s)
        """,
        (
            document_id,
            chunk_index,
            embedding,
            content_hash(text),
            model_name,
            embedder_version,
        ),
    )


@dataclass(frozen=True)
class SearchFixture:
    schema: str
    tenant_active: UUID
    tenant_other: UUID
    tenant_inactive: UUID
    tenant_empty: UUID
    document_main: UUID
    document_orthogonal: UUID
    document_other_tenant: UUID
    document_inactive_tenant: UUID
    document_queued_task: UUID
    document_other_model: UUID
    document_other_version: UUID

    def connect(self) -> psycopg.Connection:
        return scoped_connect(self.schema)


def seed_search_data(connection, schema: str) -> SearchFixture:
    with connection.cursor() as cursor:
        tenant_active = insert_tenant(cursor, True)
        tenant_other = insert_tenant(cursor, True)
        tenant_inactive = insert_tenant(cursor, False)
        tenant_empty = insert_tenant(cursor, True)

        document_main = insert_document(cursor, tenant_active, "manual.pdf")
        insert_embed_task(cursor, tenant_active, document_main, "completed")
        insert_chunk(
            cursor, document_main, 0, "primer chunk",
            vector_literal((0, 1.0)),
        )
        insert_chunk(
            cursor, document_main, 1, "segundo chunk",
            vector_literal((0, 0.6), (1, 0.8)),
            page_start=2,
            page_end=3,
        )

        document_orthogonal = insert_document(cursor, tenant_active, "notas.pdf")
        insert_embed_task(cursor, tenant_active, document_orthogonal, "completed")
        insert_chunk(
            cursor, document_orthogonal, 0, "chunk ortogonal",
            vector_literal((1, 1.0)),
        )

        document_other_tenant = insert_document(cursor, tenant_other, "otro.pdf")
        insert_embed_task(cursor, tenant_other, document_other_tenant, "completed")
        insert_chunk(
            cursor, document_other_tenant, 0, "chunk de otro tenant",
            vector_literal((0, 1.0)),
        )

        document_inactive_tenant = insert_document(
            cursor, tenant_inactive, "inactivo.pdf"
        )
        insert_embed_task(
            cursor, tenant_inactive, document_inactive_tenant, "completed"
        )
        insert_chunk(
            cursor, document_inactive_tenant, 0, "chunk inactivo",
            vector_literal((0, 1.0)),
        )

        document_queued_task = insert_document(
            cursor, tenant_active, "pendiente.pdf"
        )
        insert_embed_task(cursor, tenant_active, document_queued_task, "queued")
        insert_chunk(
            cursor, document_queued_task, 0, "chunk pendiente",
            vector_literal((0, 1.0)),
        )

        document_other_model = insert_document(cursor, tenant_active, "modelo.pdf")
        insert_embed_task(cursor, tenant_active, document_other_model, "completed")
        insert_chunk(
            cursor, document_other_model, 0, "chunk de otro modelo",
            vector_literal((0, 1.0)),
            model_name="another-model",
        )

        document_other_version = insert_document(
            cursor, tenant_active, "version.pdf"
        )
        insert_embed_task(
            cursor, tenant_active, document_other_version, "completed"
        )
        insert_chunk(
            cursor, document_other_version, 0, "chunk de otra version",
            vector_literal((0, 1.0)),
            embedder_version="sentence-transformers-v0",
        )

    return SearchFixture(
        schema=schema,
        tenant_active=tenant_active,
        tenant_other=tenant_other,
        tenant_inactive=tenant_inactive,
        tenant_empty=tenant_empty,
        document_main=document_main,
        document_orthogonal=document_orthogonal,
        document_other_tenant=document_other_tenant,
        document_inactive_tenant=document_inactive_tenant,
        document_queued_task=document_queued_task,
        document_other_model=document_other_model,
        document_other_version=document_other_version,
    )


@pytest.fixture
def search_fixture():
    schema = f"search_test_{uuid4().hex}"
    admin = psycopg.connect(database_url())

    try:
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema))
            )
        admin.commit()

        connection = scoped_connect(schema)
        try:
            for migration_name in SEARCH_MIGRATIONS:
                apply_migration(connection, migration_name)
            fixture = seed_search_data(connection, schema)
            connection.commit()
        finally:
            connection.close()

        yield fixture
    finally:
        admin.rollback()
        with admin.cursor() as cursor:
            cursor.execute(
                sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                    sql.Identifier(schema)
                )
            )
        admin.commit()
        admin.close()
