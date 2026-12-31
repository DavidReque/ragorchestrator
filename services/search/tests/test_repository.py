from uuid import uuid4

import pytest

from app.repository import SearchRepository


MODEL = "sentence-transformers/all-MiniLM-L6-v2"
VERSION = "sentence-transformers-v1"


def query_vector() -> tuple[float, ...]:
    return tuple(1.0 if index == 0 else 0.0 for index in range(384))


@pytest.fixture
def repository(search_fixture):
    return SearchRepository(search_fixture.connect)


def test_tenant_is_active_reports_active_inactive_and_missing(
    repository, search_fixture
):
    assert repository.tenant_is_active(search_fixture.tenant_active) is True
    assert repository.tenant_is_active(search_fixture.tenant_inactive) is False
    assert repository.tenant_is_active(uuid4()) is False


def test_search_orders_by_cosine_similarity_and_scores_one_minus_distance(
    repository, search_fixture
):
    results = repository.search(
        search_fixture.tenant_active, query_vector(), 10, MODEL, VERSION
    )

    assert isinstance(results, tuple)
    assert [(result.document_id, result.chunk_index) for result in results] == [
        (search_fixture.document_main, 0),
        (search_fixture.document_main, 1),
        (search_fixture.document_orthogonal, 0),
    ]
    assert [result.score for result in results] == pytest.approx(
        [1.0, 0.6, 0.0]
    )


def test_search_respects_limit(repository, search_fixture):
    results = repository.search(
        search_fixture.tenant_active, query_vector(), 2, MODEL, VERSION
    )

    assert [(result.document_id, result.chunk_index) for result in results] == [
        (search_fixture.document_main, 0),
        (search_fixture.document_main, 1),
    ]


def test_search_never_returns_other_tenant_even_when_its_vector_is_closest(
    repository, search_fixture
):
    results = repository.search(
        search_fixture.tenant_active, query_vector(), 10, MODEL, VERSION
    )

    returned_documents = {result.document_id for result in results}
    assert search_fixture.document_other_tenant not in returned_documents
    assert search_fixture.document_inactive_tenant not in returned_documents


def test_search_excludes_incomplete_embed_tasks_and_mismatched_model_or_version(
    repository, search_fixture
):
    results = repository.search(
        search_fixture.tenant_active, query_vector(), 10, MODEL, VERSION
    )

    returned_documents = {result.document_id for result in results}
    assert returned_documents == {
        search_fixture.document_main,
        search_fixture.document_orthogonal,
    }
    assert search_fixture.document_queued_task not in returned_documents
    assert search_fixture.document_other_model not in returned_documents
    assert search_fixture.document_other_version not in returned_documents


def test_search_returns_filename_chunk_index_and_content_only(
    repository, search_fixture
):
    results = repository.search(
        search_fixture.tenant_active, query_vector(), 10, MODEL, VERSION
    )

    second_chunk = results[1]
    assert second_chunk.filename == "manual.pdf"
    assert second_chunk.chunk_index == 1
    assert second_chunk.page_start == 2
    assert second_chunk.page_end == 3
    assert second_chunk.content == "segundo chunk"
    assert not hasattr(second_chunk, "storage_path")


def test_search_returns_empty_tuple_without_eligible_documents(
    repository, search_fixture
):
    assert (
        repository.search(
            search_fixture.tenant_empty, query_vector(), 10, MODEL, VERSION
        )
        == ()
    )
    assert (
        repository.search(
            search_fixture.tenant_inactive, query_vector(), 10, MODEL, VERSION
        )
        == ()
    )


def test_search_filters_by_document_ids_and_ignores_other_tenant_documents(
    repository, search_fixture
):
    results = repository.search(
        search_fixture.tenant_active,
        query_vector(),
        10,
        MODEL,
        VERSION,
        (search_fixture.document_orthogonal, search_fixture.document_other_tenant),
    )

    assert [(result.document_id, result.chunk_index) for result in results] == [
        (search_fixture.document_orthogonal, 0),
    ]


def test_search_passes_document_ids_sql_when_filter_is_present():
    from app.repository import SEARCH_BY_DOCUMENTS_SQL, SEARCH_SQL

    executed = []

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params=None):
            executed.append((sql, params))

        def fetchall(self):
            return []

    class FakeConnection:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    repo = SearchRepository(lambda: FakeConnection())
    repo._open = lambda: FakeConnection()
    tenant_id = uuid4()
    doc_id = uuid4()

    repo.search(tenant_id, query_vector(), 5, MODEL, VERSION)
    repo.search(tenant_id, query_vector(), 5, MODEL, VERSION, (doc_id,))

    assert executed[0][0] == SEARCH_SQL
    assert "document_ids" not in executed[0][1]
    assert executed[1][0] == SEARCH_BY_DOCUMENTS_SQL
    assert executed[1][1]["document_ids"] == [doc_id]


def test_search_filters_by_min_score_inclusively_and_maps_pages():
    doc_id = uuid4()
    rows = [
        (doc_id, "manual.pdf", 0, 1, 1, "chunk alto", 0.9),
        (doc_id, "manual.pdf", 1, 2, 3, "chunk limite", 0.6),
        (doc_id, "manual.pdf", 2, 4, 5, "chunk bajo", 0.2),
    ]

    class FakeCursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, sql, params=None):
            pass

        def fetchall(self):
            return rows

    class FakeConnection:
        def cursor(self):
            return FakeCursor()

        def close(self):
            pass

    repo = SearchRepository(lambda: FakeConnection())
    repo._open = lambda: FakeConnection()

    filtered = repo.search(
        uuid4(), query_vector(), 5, MODEL, VERSION, None, 0.6
    )

    assert [(r.chunk_index, r.page_start, r.page_end, r.score) for r in filtered] == [
        (0, 1, 1, 0.9),
        (1, 2, 3, 0.6),
    ]


def test_search_filters_by_min_score_in_postgres(repository, search_fixture):
    results = repository.search(
        search_fixture.tenant_active,
        query_vector(),
        10,
        MODEL,
        VERSION,
        None,
        0.6,
    )

    assert [(r.document_id, r.chunk_index, r.page_start, r.page_end) for r in results] == [
        (search_fixture.document_main, 0, 1, 1),
        (search_fixture.document_main, 1, 2, 3),
    ]


def test_hybrid_search_promotes_exact_lexical_match_and_respects_tenant_and_document_filters(
    repository, search_fixture
):
    promoted = repository.search_hybrid(
        search_fixture.tenant_active,
        "ortogonal",
        query_vector(),
        10,
        MODEL,
        VERSION,
    )
    assert [(r.document_id, r.chunk_index) for r in promoted] == [
        (search_fixture.document_orthogonal, 0),
        (search_fixture.document_main, 0),
        (search_fixture.document_main, 1),
    ]
    assert promoted[0].score > 0.5
    assert promoted[1].score == pytest.approx(0.5)

    # Tenant, readiness, model, and embedder version filters apply to both branches.
    lexical_common = repository.search_hybrid(
        search_fixture.tenant_active,
        "chunk",
        query_vector(),
        10,
        MODEL,
        VERSION,
    )
    assert {r.document_id for r in lexical_common} == {
        search_fixture.document_main,
        search_fixture.document_orthogonal,
    }

    # document_ids filters both branches and ignores documents from other tenants.
    scoped = repository.search_hybrid(
        search_fixture.tenant_active,
        "chunk",
        query_vector(),
        10,
        MODEL,
        VERSION,
        document_ids=(
            search_fixture.document_orthogonal,
            search_fixture.document_other_tenant,
        ),
    )
    assert [(r.document_id, r.chunk_index) for r in scoped] == [
        (search_fixture.document_orthogonal, 0),
    ]

    # Empty tsquery degrades cleanly to vector-only normalized RRF scores.
    punctuation_only = repository.search_hybrid(
        search_fixture.tenant_active,
        "???",
        query_vector(),
        10,
        MODEL,
        VERSION,
    )
    assert [(r.document_id, r.chunk_index) for r in punctuation_only] == [
        (search_fixture.document_main, 0),
        (search_fixture.document_main, 1),
        (search_fixture.document_orthogonal, 0),
    ]
    assert all(0.0 < r.score <= 0.5 for r in punctuation_only)

    # min_score filters against normalized RRF scores.
    thresholded = repository.search_hybrid(
        search_fixture.tenant_active,
        "ortogonal",
        query_vector(),
        10,
        MODEL,
        VERSION,
        min_score=0.51,
    )
    assert [(r.document_id, r.chunk_index) for r in thresholded] == [
        (search_fixture.document_orthogonal, 0),
    ]


def test_search_and_hybrid_filter_by_metadata(repository, search_fixture):
    with search_fixture.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE documents SET metadata = %s::jsonb WHERE id = %s",
                ('{"department": "legal", "year": 2026}', search_fixture.document_main),
            )
            cur.execute(
                "UPDATE documents SET metadata = %s::jsonb WHERE id = %s",
                ('{"department": "finance", "year": 2026}', search_fixture.document_orthogonal),
            )
        conn.commit()

    semantic = repository.search(
        search_fixture.tenant_active,
        query_vector(),
        10,
        MODEL,
        VERSION,
        metadata_filter={"department": "legal"},
    )
    assert {r.document_id for r in semantic} == {search_fixture.document_main}

    hybrid = repository.search_hybrid(
        search_fixture.tenant_active,
        "chunk",
        query_vector(),
        10,
        MODEL,
        VERSION,
        metadata_filter={"year": 2026},
    )
    assert {r.document_id for r in hybrid} == {
        search_fixture.document_main,
        search_fixture.document_orthogonal,
    }

    combined = repository.search_hybrid(
        search_fixture.tenant_active,
        "chunk",
        query_vector(),
        10,
        MODEL,
        VERSION,
        document_ids=(search_fixture.document_orthogonal,),
        metadata_filter={"department": "legal"},
    )
    assert combined == ()


def test_fetch_chunks_by_indices_enforces_tenant_isolation_and_reads_unit_type(
    repository, search_fixture
):
    with search_fixture.connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO document_pages (document_id, page_number, text_content, metadata)
                VALUES (%s, 2, 'contenido hoja', '{"unit_type": "sheet"}'::jsonb)
                """,
                (search_fixture.document_main,),
            )
        conn.commit()

    keys = (
        (search_fixture.document_main, 0),
        (search_fixture.document_main, 1),
        (search_fixture.document_main, 99),
        (search_fixture.document_orthogonal, 0),
        (search_fixture.document_other_tenant, 0),
        (search_fixture.document_inactive_tenant, 0),
        (search_fixture.document_queued_task, 0),
    )
    records = repository.fetch_chunks_by_indices(search_fixture.tenant_active, keys)
    by_key = {(record.document_id, record.chunk_index): record for record in records}

    assert set(by_key) == {
        (search_fixture.document_main, 0),
        (search_fixture.document_main, 1),
        (search_fixture.document_orthogonal, 0),
    }
    assert by_key[(search_fixture.document_main, 0)].unit_type is None
    assert by_key[(search_fixture.document_main, 1)].unit_type == "sheet"
    assert by_key[(search_fixture.document_orthogonal, 0)].unit_type is None
    assert (
        repository.fetch_chunks_by_indices(search_fixture.tenant_inactive, keys) == ()
    )
    assert (
        repository.fetch_chunks_by_indices(search_fixture.tenant_active, ()) == ()
    )
