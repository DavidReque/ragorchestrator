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
