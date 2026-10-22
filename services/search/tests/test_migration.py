from pathlib import Path


MIGRATIONS_DIR = Path(__file__).resolve().parents[3] / "db" / "migrations"

INDEX_NAME = "document_embeddings_embedding_hnsw_idx"


def read_migration(name: str) -> str:
    return (MIGRATIONS_DIR / name).read_text(encoding="utf-8")


def fetch_index_definition(connection) -> tuple | None:
    with connection.cursor() as cursor:
        cursor.execute(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = current_schema()
              AND tablename = 'document_embeddings'
              AND indexname = %s
            """,
            (INDEX_NAME,),
        )
        return cursor.fetchone()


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
