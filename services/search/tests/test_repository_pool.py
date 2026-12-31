from contextlib import contextmanager
import json
from uuid import uuid4

import pytest

import app.repository as repository_module
from app.config import EmbeddingConfig, PoolConfig, Settings
from app.repository import (
    FETCH_CHUNKS_BY_INDICES_SQL,
    HYBRID_CANDIDATE_MULTIPLIER,
    HYBRID_MAX_CANDIDATES,
    HYBRID_MIN_CANDIDATES,
    LEXICAL_SEARCH_BY_DOCUMENTS_SQL,
    RRF_K,
    SEARCH_BY_DOCUMENTS_SQL,
    ChunkRecord,
    SearchRepository,
    SearchResult,
    _fuse_rrf,
    create_search_pool,
)


class _FakeCursor:
    def __init__(self, *, fetchone_result=None, fetchall_result=()):
        self.fetchone_result = fetchone_result
        self.fetchall_result = fetchall_result
        self.executed = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        self.executed.append((sql, params))

    def fetchone(self):
        return self.fetchone_result

    def fetchall(self):
        return self.fetchall_result


class _FakeConnection:
    def __init__(self, *, fetchone_result=None, fetchall_result=()):
        self.fetchone_result = fetchone_result
        self.fetchall_result = fetchall_result
        self.close_calls = 0

    def cursor(self):
        return _FakeCursor(
            fetchone_result=self.fetchone_result,
            fetchall_result=self.fetchall_result,
        )

    def close(self):
        self.close_calls += 1


class _FakePool:
    def __init__(self, connection):
        self._connection = connection
        self.open_calls = 0
        self.close_calls = 0
        self.enter_calls = 0
        self.exit_calls = 0

    def open(self):
        self.open_calls += 1

    def close(self):
        self.close_calls += 1

    @contextmanager
    def connection(self):
        self.enter_calls += 1
        try:
            yield self._connection
        finally:
            self.exit_calls += 1


def test_repository_requires_exactly_one_of_factory_or_pool():
    with pytest.raises(ValueError):
        SearchRepository()

    with pytest.raises(ValueError):
        SearchRepository(lambda: None, pool=object())


def test_pooled_repository_opens_lazily_borrows_connections_without_register_vector_and_closes(
    monkeypatch,
):
    fake_conn = _FakeConnection(fetchone_result=(True,), fetchall_result=[])
    fake_pool = _FakePool(fake_conn)

    def fail_register_vector(_connection):
        raise AssertionError("register_vector should not be called in pool mode")

    monkeypatch.setattr(repository_module, "register_vector", fail_register_vector)

    repo = SearchRepository(pool=fake_pool)
    assert fake_pool.open_calls == 0

    repo.ping()
    assert repo.tenant_is_active(uuid4()) is True
    assert repo.search(uuid4(), (0.1, 0.2), 5, "model", "v1") == ()

    assert fake_pool.open_calls == 1
    assert fake_pool.enter_calls == 3
    assert fake_pool.exit_calls == 3
    assert fake_conn.close_calls == 0

    repo.close()
    assert fake_pool.close_calls == 1

    repo.ping()
    assert fake_pool.open_calls == 2
    assert fake_pool.enter_calls == 4
    assert fake_pool.exit_calls == 4


def test_create_search_pool_passes_bounds_autocommit_register_vector_and_lazy_open(
    monkeypatch,
):
    captured = {}
    sentinel = object()

    def fake_connection_pool(**kwargs):
        captured.update(kwargs)
        return sentinel

    monkeypatch.setattr(repository_module, "ConnectionPool", fake_connection_pool)

    settings = Settings(
        database_url="postgres://user:pass@db:5432/rag",
        http_addr=":8090",
        embedding=EmbeddingConfig(
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            dimensions=384,
            version="sentence-transformers-v1",
        ),
        sentence_transformers_home="/opt/model-cache",
        db_pool=PoolConfig(min_size=2, max_size=15, timeout_seconds=7.5),
    )

    pool = create_search_pool(settings)

    assert pool is sentinel
    assert captured["conninfo"] == settings.database_url
    assert captured["min_size"] == 2
    assert captured["max_size"] == 15
    assert captured["timeout"] == 7.5
    assert captured["kwargs"] == {"autocommit": True}
    assert captured["configure"] is repository_module.register_vector
    assert captured["open"] is False


def test_connection_factory_mode_preserves_open_hook():
    fake_conn = _FakeConnection(fetchall_result=[])
    repo = SearchRepository(lambda: fake_conn)
    repo._open = lambda: fake_conn

    results = repo.search(uuid4(), (0.1, 0.2), 5, "model", "v1")

    assert results == ()
    assert fake_conn.close_calls == 1


def _make_result(doc_id, chunk_index: int, score: float, content: str = "texto") -> SearchResult:
    return SearchResult(
        document_id=doc_id,
        filename=f"{chunk_index}.pdf",
        chunk_index=chunk_index,
        page_start=1,
        page_end=1,
        content=content,
        score=score,
    )


def test_fuse_rrf_boosts_chunks_in_both_branches_and_normalizes_to_unit_interval():
    doc_a = uuid4()
    doc_b = uuid4()
    low_uuid, high_uuid = sorted((doc_a, doc_b), key=str)

    both_first = _make_result(high_uuid, 0, 0.9)
    semantic_only_first = _make_result(low_uuid, 1, 0.95)
    tie_low = _make_result(low_uuid, 2, 0.5)
    tie_high = _make_result(high_uuid, 2, 0.5)

    fused = _fuse_rrf(
        semantic_results=(both_first, tie_high),
        lexical_results=(both_first, tie_low),
        limit=10,
    )

    assert RRF_K == 60
    assert [(r.document_id, r.chunk_index) for r in fused] == [
        (high_uuid, 0),
        (low_uuid, 2),
        (high_uuid, 2),
    ]
    assert fused[0].score == pytest.approx(1.0)
    expected_rank_2_score = (1.0 / (RRF_K + 2)) / (2.0 / (RRF_K + 1))
    assert fused[1].score == pytest.approx(expected_rank_2_score)
    assert fused[2].score == pytest.approx(expected_rank_2_score)

    single_branch = _fuse_rrf(
        semantic_results=(semantic_only_first,),
        lexical_results=(),
        limit=10,
    )
    assert single_branch[0].score == pytest.approx(0.5)


def test_fuse_rrf_handles_empty_lexical_branch_and_applies_min_score():
    doc_id = uuid4()
    first = _make_result(doc_id, 0, 0.99)
    second = _make_result(doc_id, 1, 0.80)

    fused = _fuse_rrf(
        semantic_results=(first, second),
        lexical_results=(),
        limit=10,
    )

    assert len(fused) == 2
    assert all(0.0 < item.score <= 0.5 for item in fused)
    assert fused[0].score == pytest.approx(0.5)
    assert fused[1].score == pytest.approx((1.0 / (RRF_K + 2)) / (2.0 / (RRF_K + 1)))

    filtered = _fuse_rrf(
        semantic_results=(first, second),
        lexical_results=(),
        limit=10,
        min_score=0.495,
    )
    assert [(r.document_id, r.chunk_index) for r in filtered] == [(doc_id, 0)]


def test_search_hybrid_uses_single_pooled_connection_and_document_ids_filter():
    executed = []

    class _RecordingCursor:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            executed.append((sql, params))

        def fetchall(self):
            return []

    class _RecordingConnection:
        def cursor(self):
            return _RecordingCursor()

        def close(self):
            pass

    fake_pool = _FakePool(_RecordingConnection())
    repo = SearchRepository(pool=fake_pool)
    tenant_id = uuid4()
    doc_ids = (uuid4(), uuid4())

    results = repo.search_hybrid(
        tenant_id=tenant_id,
        query_text="error E-402",
        vector=(0.1, 0.2),
        limit=8,
        model_name="model",
        embedder_version="v1",
        document_ids=doc_ids,
    )

    expected_candidate_limit = min(
        max(8 * HYBRID_CANDIDATE_MULTIPLIER, HYBRID_MIN_CANDIDATES),
        HYBRID_MAX_CANDIDATES,
    )
    assert expected_candidate_limit == 32
    assert results == ()
    assert fake_pool.enter_calls == 1
    assert fake_pool.exit_calls == 1
    assert len(executed) == 2
    assert executed[0][0] == SEARCH_BY_DOCUMENTS_SQL
    assert executed[0][1]["limit"] == expected_candidate_limit
    assert executed[0][1]["document_ids"] == list(doc_ids)
    assert executed[1][0] == LEXICAL_SEARCH_BY_DOCUMENTS_SQL
    assert executed[1][1]["query_text"] == "error E-402"
    assert executed[1][1]["limit"] == expected_candidate_limit
    assert executed[1][1]["document_ids"] == list(doc_ids)


def test_search_and_search_hybrid_apply_metadata_filter_sql_and_params():
    executed = []

    class _RecordingCursor:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            executed.append((sql, params))

        def fetchall(self):
            return []

    class _RecordingConnection:
        def cursor(self):
            return _RecordingCursor()

        def close(self):
            pass

    repo = SearchRepository(pool=_FakePool(_RecordingConnection()))
    tenant_id = uuid4()
    doc_ids = (uuid4(),)
    metadata_filter = {"department": "legal", "year": 2026}

    repo.search(
        tenant_id=tenant_id,
        vector=(0.1, 0.2),
        limit=5,
        model_name="model",
        embedder_version="v1",
        metadata_filter=metadata_filter,
    )
    repo.search_hybrid(
        tenant_id=tenant_id,
        query_text="contrato",
        vector=(0.1, 0.2),
        limit=5,
        model_name="model",
        embedder_version="v1",
        document_ids=doc_ids,
        metadata_filter=metadata_filter,
    )
    repo.search(
        tenant_id=tenant_id,
        vector=(0.1, 0.2),
        limit=5,
        model_name="model",
        embedder_version="v1",
    )

    assert len(executed) == 4
    for sql_text, params in executed[:3]:
        assert "AND d.metadata @> %(metadata_filter)s::jsonb" in sql_text
        assert params["metadata_filter"] == json.dumps(metadata_filter)
    assert "d.id = ANY(%(document_ids)s)" not in executed[0][0]
    assert "d.id = ANY(%(document_ids)s)" in executed[1][0]
    assert "d.id = ANY(%(document_ids)s)" in executed[2][0]
    assert "metadata_filter" not in executed[3][0]
    assert "metadata_filter" not in executed[3][1]


def test_fetch_chunks_by_indices_batches_dedupes_skips_negative_and_maps_records():
    executed = []
    tenant_id = uuid4()
    doc_a = uuid4()
    doc_b = uuid4()
    rows = [
        (doc_a, 0, 1, 1, "primero", None),
        (doc_b, 2, 3, 4, "hoja", "sheet"),
    ]

    class _RecordingCursor:
        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def execute(self, sql, params=None):
            executed.append((sql, params))

        def fetchall(self):
            return rows

    class _RecordingConnection:
        def cursor(self):
            return _RecordingCursor()

        def close(self):
            pass

    fake_pool = _FakePool(_RecordingConnection())
    repo = SearchRepository(pool=fake_pool)

    assert repo.fetch_chunks_by_indices(tenant_id, ()) == ()
    assert repo.fetch_chunks_by_indices(tenant_id, ((doc_a, -1),)) == ()
    assert fake_pool.enter_calls == 0

    records = repo.fetch_chunks_by_indices(
        tenant_id,
        ((doc_a, -2), (doc_a, 0), (doc_b, 2), (doc_a, 0), (doc_b, -1)),
    )

    assert fake_pool.enter_calls == 1
    assert fake_pool.exit_calls == 1
    assert len(executed) == 1
    sql_text, params = executed[0]
    assert sql_text == FETCH_CHUNKS_BY_INDICES_SQL
    assert "WHERE d.tenant_id = %(tenant_id)s" in sql_text
    assert "AND tn.is_active" in sql_text
    assert "LEFT JOIN document_pages" in sql_text
    assert params == {
        "tenant_id": tenant_id,
        "document_ids": [doc_a, doc_b],
        "chunk_indices": [0, 2],
    }
    assert records == (
        ChunkRecord(
            document_id=doc_a,
            chunk_index=0,
            page_start=1,
            page_end=1,
            content="primero",
            unit_type=None,
        ),
        ChunkRecord(
            document_id=doc_b,
            chunk_index=2,
            page_start=3,
            page_end=4,
            content="hoja",
            unit_type="sheet",
        ),
    )
