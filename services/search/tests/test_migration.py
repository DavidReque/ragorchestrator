from pathlib import Path


MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"

INDEX_NAME = "document_embeddings_embedding_hnsw_idx"
HYBRID_INDEX_NAME = "document_chunks_search_vector_gin_idx"


def read_migration(name: str) -> str:
    return (MIGRATIONS_DIR / name).read_text(encoding="utf-8")


def fetch_index_definition(
    connection,
    tablename: str = "document_embeddings",
    index_name: str = INDEX_NAME,
) -> tuple | None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = current_schema()
              AND tablename = %s
              AND indexname = %s
            """,
            (tablename, index_name),
        )
        return cursor.fetchone()


def fetch_search_vector_column(connection) -> tuple | None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT data_type, is_generated
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'document_chunks'
              AND column_name = 'search_vector'
            """
        )
        return cursor.fetchone()


def assert_hybrid_search_migrated(connection) -> None:
    assert fetch_search_vector_column(connection) == ("tsvector", "ALWAYS")
    row = fetch_index_definition(
        connection, "document_chunks", HYBRID_INDEX_NAME
    )
    assert row is not None
    assert "USING gin" in row[0]


def test_phase_5_migration_creates_hnsw_cosine_index(database_connection):
    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000006_search.up.sql"))
    database_connection.commit()

    row = fetch_index_definition(database_connection)

    assert row is not None
    definition = row[0]
    assert "USING hnsw" in definition
    assert "vector_cosine_ops" in definition


def test_phase_5_migration_down_drops_index_and_up_restores(
    database_connection,
):
    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000006_search.up.sql"))
    database_connection.commit()
    assert fetch_index_definition(database_connection) is not None

    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000006_search.down.sql"))
    database_connection.commit()
    assert fetch_index_definition(database_connection) is None

    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000006_search.up.sql"))
    database_connection.commit()
    assert fetch_index_definition(database_connection) is not None


def test_phase_17_migration_creates_search_vector_and_gin_index(
    database_connection,
):
    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000010_hybrid_search.up.sql"))
    database_connection.commit()

    assert_hybrid_search_migrated(database_connection)


def test_phase_17_migration_down_drops_column_and_index_and_up_restores(
    database_connection,
):
    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000010_hybrid_search.up.sql"))
    database_connection.commit()
    assert_hybrid_search_migrated(database_connection)

    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000010_hybrid_search.down.sql"))
    database_connection.commit()
    assert fetch_search_vector_column(database_connection) is None
    assert (
        fetch_index_definition(
            database_connection, "document_chunks", HYBRID_INDEX_NAME
        )
        is None
    )

    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000010_hybrid_search.up.sql"))
    database_connection.commit()
    assert_hybrid_search_migrated(database_connection)


def test_phase_20_migration_is_idempotent_after_phase_2_and_down_keeps_column(
    database_connection,
):
    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000011_document_metadata.up.sql"))
    database_connection.commit()
    assert (
        fetch_index_definition(
            database_connection, "documents", "documents_metadata_gin_idx"
        )
        is not None
    )

    with database_connection.cursor() as cursor:
        cursor.execute(read_migration("000011_document_metadata.down.sql"))
        cursor.execute(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'documents'
              AND column_name = 'metadata'
            """
        )
        col = cursor.fetchone()
    database_connection.commit()
    assert col == ("metadata",)
    assert (
        fetch_index_definition(
            database_connection, "documents", "documents_metadata_gin_idx"
        )
        is None
    )
