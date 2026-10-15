import json
import logging
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.chunker import ChunkResult, PageInput
from app.config import EmbeddingConfig, Settings
from app.repository import ClaimResult
from app.worker import process_message


TASK_ID = UUID("11111111-1111-4111-8111-111111111111")
DOCUMENT_ID = UUID("22222222-2222-4222-8222-222222222222")
TENANT_ID = UUID("33333333-3333-4333-8333-333333333333")


VALID_PAYLOAD = {
    "chunk_size_chars": 4000,
    "chunk_overlap_chars": 400,
    "chunker_version": "chars-v1",
}


class FakeChannel:
    def __init__(self, events):
        self.events = events
        self.acked = []
        self.rejected = []
        self.nacked = []

    def basic_ack(self, *, delivery_tag):
        self.events.append("ack")
        self.acked.append(delivery_tag)

    def basic_reject(self, *, delivery_tag, requeue):
        self.events.append("reject")
        self.rejected.append((delivery_tag, requeue))

    def basic_nack(self, *, delivery_tag, requeue):
        self.events.append("nack")
        self.nacked.append((delivery_tag, requeue))


class FakeRepository:
    def __init__(self, events):
        self.events = events
        self.calls = []
        self.claim_result = None
        self.fetch_result = (
            PageInput(page_number=1, text_content="first page content"),
            PageInput(page_number=2, text_content="second page content"),
        )
        self.completed_chunks = None
        self.completed_embedding = None
        self.failed_messages = []
        self.retried_messages = []
        self.retry_result = False
        self.claim_error = None
        self.fetch_error = None
        self.complete_error = None
        self.fail_error = None
        self.retry_error = None

    def claim_task(self, event):
        self.events.append("claim")
        self.calls.append("claim")
        if self.claim_error:
            raise self.claim_error
        if self.claim_result is not None:
            return self.claim_result
        return ClaimResult(True, False, 1, dict(VALID_PAYLOAD))

    def fetch_pages(self, event):
        self.events.append("fetch")
        self.calls.append("fetch")
        if self.fetch_error:
            raise self.fetch_error
        return self.fetch_result

    def complete_task(self, event, chunks, embedding):
        self.events.append("complete")
        self.calls.append("complete")
        self.completed_chunks = chunks
        self.completed_embedding = embedding
        if self.complete_error:
            raise self.complete_error

    def fail_task(self, event, message):
        self.events.append("fail")
        self.calls.append("fail")
        self.failed_messages.append(message)
        if self.fail_error:
            raise self.fail_error

    def retry_or_fail(self, event, message, max_attempts):
        self.events.append("retry")
        self.calls.append("retry")
        self.retried_messages.append((message, max_attempts))
        if self.retry_error:
            raise self.retry_error
        return self.retry_result


@pytest.fixture
def events():
    return []


@pytest.fixture
def fake_channel(events):
    return FakeChannel(events)


@pytest.fixture
def repository(events):
    return FakeRepository(events)


@pytest.fixture
def settings():
    return Settings(
        database_url="postgres://db/rag",
        rabbitmq_url="amqp://rabbit",
        rabbitmq_exchange="rag.events",
        rabbitmq_queue="document-chunking",
        rabbitmq_routing_key="document.chunk",
        chunk_size_chars=4000,
        chunk_overlap_chars=400,
        chunker_max_attempts=3,
        chunker_version="chars-v1",
        embedding=EmbeddingConfig(
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            dimensions=384,
            version="sentence-transformers-v1",
        ),
    )


@pytest.fixture
def valid_body():
    return json.dumps(
        {
            "event_type": "document.chunk",
            "version": 1,
            "task_id": str(TASK_ID),
            "document_id": str(DOCUMENT_ID),
            "tenant_id": str(TENANT_ID),
        }
    ).encode()


@pytest.fixture
def method():
    return lambda delivery_tag: SimpleNamespace(delivery_tag=delivery_tag)


def invalid_chunker(pages, size_chars, overlap_chars, version):
    raise ValueError("invalid chunking window")


def unexpected_failure(pages, size_chars, overlap_chars, version):
    raise RuntimeError("temporary chunking failure")


def test_invalid_event_is_rejected_without_requeue(
    fake_channel, repository, settings, method
):
    process_message(fake_channel, method(7), None, b"{}", repository, settings)

    assert fake_channel.rejected == [(7, False)]
    assert not fake_channel.acked
    assert not fake_channel.nacked
    assert repository.calls == []


@pytest.mark.parametrize(
    "claim_result",
    [
        ClaimResult(False, True, 2, dict(VALID_PAYLOAD)),
        ClaimResult(False, False, 0, None),
    ],
)
def test_missing_or_terminal_task_is_acknowledged(
    fake_channel, repository, settings, method, valid_body, claim_result
):
    repository.claim_result = claim_result

    process_message(fake_channel, method(11), None, valid_body, repository, settings)

    assert fake_channel.acked == [11]
    assert fake_channel.nacked == []
    assert repository.calls == ["claim"]


def test_pending_nonclaimable_task_with_payload_requeues(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.claim_result = ClaimResult(False, False, 2, dict(VALID_PAYLOAD))

    process_message(fake_channel, method(20), None, valid_body, repository, settings)

    assert fake_channel.nacked == [(20, True)]
    assert fake_channel.acked == []
    assert events == ["claim", "nack"]


def test_success_fetches_chunks_completes_before_ack(
    fake_channel,
    repository,
    settings,
    method,
    valid_body,
    events,
    caplog,
):
    caplog.set_level(logging.INFO, logger="app.worker")

    process_message(fake_channel, method(8), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fetch", "complete"]
    assert fake_channel.acked == [8]
    assert events == ["claim", "fetch", "complete", "ack"]
    assert repository.completed_chunks is not None
    assert len(repository.completed_chunks) > 0
    assert repository.completed_embedding is settings.embedding
    assert "completed chunk event" in caplog.text


def test_invalid_task_payload_is_failed_and_acked(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.claim_result = ClaimResult(True, False, 1, {"unexpected": "payload"})

    process_message(fake_channel, method(9), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fail"]
    assert fake_channel.acked == [9]
    assert events == ["claim", "fail", "ack"]


@pytest.mark.parametrize("payload", [None, [], "invalid"])
def test_non_object_task_payload_is_failed_and_acked(
    fake_channel, repository, settings, method, valid_body, events, payload
):
    repository.claim_result = ClaimResult(True, False, 1, payload)

    process_message(fake_channel, method(22), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fail"]
    assert fake_channel.acked == [22]
    assert fake_channel.nacked == []
    assert events == ["claim", "fail", "ack"]


def test_chunking_value_error_is_failed_and_acked(
    fake_channel, repository, settings, method, valid_body, events
):
    process_message(
        fake_channel,
        method(10),
        None,
        valid_body,
        repository,
        settings,
        chunker=invalid_chunker,
    )

    assert repository.calls == ["claim", "fetch", "fail"]
    assert fake_channel.acked == [10]
    assert events == ["claim", "fetch", "fail", "ack"]


def test_transient_chunking_error_is_nacked_with_requeue(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.retry_result = True

    process_message(
        fake_channel,
        method(12),
        None,
        valid_body,
        repository,
        settings,
        chunker=unexpected_failure,
    )

    assert repository.calls == ["claim", "fetch", "retry"]
    assert fake_channel.nacked == [(12, True)]
    assert events == ["claim", "fetch", "retry", "nack"]
    assert repository.retried_messages[0][1] == 3


def test_max_attempts_exhausted_acks_after_retry_or_fail(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.retry_result = False

    process_message(
        fake_channel,
        method(13),
        None,
        valid_body,
        repository,
        settings,
        chunker=unexpected_failure,
    )

    assert repository.calls == ["claim", "fetch", "retry"]
    assert fake_channel.acked == [13]
    assert fake_channel.nacked == []
    assert events == ["claim", "fetch", "retry", "ack"]


def test_fetch_pages_error_is_failed_and_acked(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.fetch_error = ValueError("document is not completed: processing")

    process_message(fake_channel, method(14), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fetch", "fail"]
    assert fake_channel.acked == [14]
    assert events == ["claim", "fetch", "fail", "ack"]


def test_transient_fetch_pages_error_is_retried(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.fetch_error = RuntimeError("database unavailable")
    repository.retry_result = True

    process_message(fake_channel, method(23), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fetch", "retry"]
    assert fake_channel.acked == []
    assert fake_channel.nacked == [(23, True)]
    assert events == ["claim", "fetch", "retry", "nack"]


def test_empty_pages_are_failed_and_acked(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.fetch_result = ()

    process_message(fake_channel, method(15), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fetch", "fail"]
    assert fake_channel.acked == [15]
    assert events == ["claim", "fetch", "fail", "ack"]


def test_repository_failure_before_claim_is_nacked(
    fake_channel, repository, settings, method, valid_body
):
    repository.claim_error = RuntimeError("database unavailable")

    process_message(fake_channel, method(16), None, valid_body, repository, settings)

    assert fake_channel.nacked == [(16, True)]
    assert not fake_channel.acked


def test_failure_to_record_permanent_error_is_nacked(
    fake_channel, repository, settings, method, valid_body
):
    repository.fail_error = RuntimeError("database unavailable")

    process_message(
        fake_channel,
        method(17),
        None,
        valid_body,
        repository,
        settings,
        chunker=invalid_chunker,
    )

    assert fake_channel.nacked == [(17, True)]
    assert not fake_channel.acked


def test_failure_to_record_retry_is_nacked(
    fake_channel, repository, settings, method, valid_body
):
    repository.retry_error = RuntimeError("database unavailable")

    process_message(
        fake_channel,
        method(18),
        None,
        valid_body,
        repository,
        settings,
        chunker=unexpected_failure,
    )

    assert fake_channel.nacked == [(18, True)]
    assert not fake_channel.acked


def test_completion_error_is_retried_before_broker_decision(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.complete_error = RuntimeError("database unavailable")
    repository.retry_result = True

    process_message(fake_channel, method(19), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fetch", "complete", "retry"]
    assert fake_channel.nacked == [(19, True)]
    assert events == ["claim", "fetch", "complete", "retry", "nack"]


def test_chunker_receives_payload_config_not_settings(
    fake_channel, repository, settings, method, valid_body
):
    assert settings.chunk_size_chars == 4000
    assert settings.chunk_overlap_chars == 400
    assert settings.chunker_version == "chars-v1"
    repository.claim_result = ClaimResult(
        True,
        False,
        1,
        {
            "chunk_size_chars": 10,
            "chunk_overlap_chars": 2,
            "chunker_version": "chars-v9",
        },
    )
    observed = {}

    def recording_chunker(pages, size_chars, overlap_chars, version):
        observed["pages"] = pages
        observed["size_chars"] = size_chars
        observed["overlap_chars"] = overlap_chars
        observed["version"] = version
        return (
            ChunkResult(
                chunk_index=0,
                text_content="recorded",
                page_start=1,
                page_end=1,
                char_start=0,
                char_end=8,
                content_hash="hash",
                chunker_version=version,
            ),
        )

    process_message(
        fake_channel,
        method(21),
        None,
        valid_body,
        repository,
        settings,
        chunker=recording_chunker,
    )

    assert observed["size_chars"] == 10
    assert observed["overlap_chars"] == 2
    assert observed["version"] == "chars-v9"
    assert observed["pages"] == repository.fetch_result
    assert fake_channel.acked == [21]
