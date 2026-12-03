from contextlib import contextmanager
from uuid import uuid4

import pytest

import app.repository as repository_module
from app.config import EmbeddingConfig, PoolConfig, Settings
from app.repository import SearchRepository, create_search_pool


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
