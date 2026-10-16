import json
import logging
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.config import EmbeddingConfig, Settings
from app.provider import EmbeddedChunk
from app.repository import ClaimResult
from app.worker import process_message


TASK_ID = UUID("11111111-1111-4111-8111-111111111111")
DOCUMENT_ID = UUID("22222222-2222-4222-8222-222222222222")
TENANT_ID = UUID("33333333-3333-4333-8333-333333333333")

VALID_PAYLOAD = {
    "embedding_model": "sentence-transformers/all-MiniLM-L6-v2",
    "embedding_dimension": 3,
    "embedder_version": "sentence-transformers-v1",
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


class FakeProvider:
    def __init__(self, events):
        self.events = events
        self.calls = []
        self.vectors = None
        self.error = None

    def embed(self, texts, config):
        self.events.append("embed")
        self.calls.append((texts, config))
        if self.error:
            raise self.error
        self.vectors = tuple(
            tuple(0.5 for _ in range(config.dimensions)) for _ in texts
        )
        return self.vectors


class FakeRepository:
    def __init__(self, events):
        self.events = events
        self.calls = []
        self.claim_result = None
        self.fetch_result = (
            SimpleNamespace(
                chunk_index=0, text_content="first", content_hash="a" * 64
            ),
            SimpleNamespace(
                chunk_index=1, text_content="second", content_hash="b" * 64
            ),
        )
        self.completed_embeddings = None
        self.completed_config = None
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

    def fetch_chunks(self, event):
        self.events.append("fetch")
        self.calls.append("fetch")
        if self.fetch_error:
            raise self.fetch_error
        return self.fetch_result

    def complete_task(self, event, embeddings, config):
        self.events.append("complete")
        self.calls.append("complete")
        self.completed_embeddings = embeddings
        self.completed_config = config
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
def provider(events):
    return FakeProvider(events)


@pytest.fixture
def settings():
    return Settings(
        database_url="postgres://db/rag",
        rabbitmq_url="amqp://rabbit",
        rabbitmq_exchange="rag.events",
        rabbitmq_queue="document-embedding",
        rabbitmq_routing_key="document.embed",
        embedding=EmbeddingConfig(
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            dimensions=384,
            version="sentence-transformers-v1",
        ),
        embedding_batch_size=32,
        embedder_max_attempts=3,
    )


@pytest.fixture
def valid_body():
    return json.dumps(
        {
            "event_type": "document.embed",
            "version": 1,
            "task_id": str(TASK_ID),
            "document_id": str(DOCUMENT_ID),
            "tenant_id": str(TENANT_ID),
        }
    ).encode()


@pytest.fixture
def method():
    return lambda delivery_tag: SimpleNamespace(delivery_tag=delivery_tag)


def test_invalid_event_is_rejected_without_requeue(
    fake_channel, repository, provider, settings, method
):
    process_message(
        fake_channel, method(7), None, b"{}", repository, settings, provider
    )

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
    fake_channel,
    repository,
    provider,
    settings,
    method,
    valid_body,
    claim_result,
):
    repository.claim_result = claim_result

    process_message(
        fake_channel, method(11), None, valid_body, repository, settings, provider
    )

    assert fake_channel.acked == [11]
    assert fake_channel.nacked == []
    assert repository.calls == ["claim"]


def test_invalid_task_payload_is_failed_and_acked(
    fake_channel, repository, provider, settings, method, valid_body, events
):
    repository.claim_result = ClaimResult(True, False, 1, {"unexpected": "payload"})

    process_message(
        fake_channel, method(9), None, valid_body, repository, settings, provider
    )

    assert repository.calls == ["claim", "fail"]
    assert fake_channel.acked == [9]
    assert events == ["claim", "fail", "ack"]


def test_success_calls_in_correct_order(
    fake_channel, repository, provider, settings, method, valid_body, events, caplog
):
    caplog.set_level(logging.INFO, logger="app.worker")

    process_message(
        fake_channel, method(8), None, valid_body, repository, settings, provider
    )

    assert repository.calls == ["claim", "fetch", "complete"]
    assert fake_channel.acked == [8]
    assert events == ["claim", "fetch", "embed", "complete", "ack"]
    assert len(repository.completed_embeddings) == 2
    assert "completed embed event" in caplog.text


def test_empty_chunks_complete_with_empty_tuple(
    fake_channel, repository, provider, settings, method, valid_body, events
):
    repository.fetch_result = ()

    process_message(
        fake_channel, method(15), None, valid_body, repository, settings, provider
    )

    assert repository.calls == ["claim", "fetch", "complete"]
    assert fake_channel.acked == [15]
    assert repository.completed_embeddings == ()
    assert events == ["claim", "fetch", "complete", "ack"]


def test_provider_wrong_dimension_is_permanent_failure(
    fake_channel, repository, provider, settings, method, valid_body, events
):
    provider.error = ValueError("dimension mismatch")

    process_message(
        fake_channel, method(10), None, valid_body, repository, settings, provider
    )

    assert repository.calls == ["claim", "fetch", "fail"]
    assert fake_channel.acked == [10]
    assert events == ["claim", "fetch", "embed", "fail", "ack"]


def test_provider_transient_error_nacks_with_requeue(
    fake_channel, repository, provider, settings, method, valid_body, events
):
    provider.error = RuntimeError("model unavailable")
    repository.retry_result = True

    process_message(
        fake_channel, method(12), None, valid_body, repository, settings, provider
    )

    assert repository.calls == ["claim", "fetch", "retry"]
    assert fake_channel.nacked == [(12, True)]
    assert events == ["claim", "fetch", "embed", "retry", "nack"]


def test_repository_failure_before_claim_nacks(
    fake_channel, repository, provider, settings, method, valid_body
):
    repository.claim_error = RuntimeError("database unavailable")

    process_message(
        fake_channel, method(16), None, valid_body, repository, settings, provider
    )

    assert fake_channel.nacked == [(16, True)]
    assert not fake_channel.acked


def test_failure_to_record_permanent_error_nacks(
    fake_channel, repository, provider, settings, method, valid_body
):
    repository.fail_error = RuntimeError("database unavailable")
    provider.error = ValueError("dimension mismatch")

    process_message(
        fake_channel, method(17), None, valid_body, repository, settings, provider
    )

    assert fake_channel.nacked == [(17, True)]
    assert not fake_channel.acked


def test_failure_to_record_retry_nacks(
    fake_channel, repository, provider, settings, method, valid_body
):
    repository.retry_error = RuntimeError("database unavailable")
    provider.error = RuntimeError("model unavailable")

    process_message(
        fake_channel, method(18), None, valid_body, repository, settings, provider
    )

    assert fake_channel.nacked == [(18, True)]
    assert not fake_channel.acked


def test_max_attempts_reached_acks_after_repository_marks_failed(
    fake_channel, repository, provider, settings, method, valid_body, events
):
    repository.retry_result = False
    provider.error = RuntimeError("model unavailable")

    process_message(
        fake_channel, method(13), None, valid_body, repository, settings, provider
    )

    assert repository.calls == ["claim", "fetch", "retry"]
    assert fake_channel.acked == [13]
    assert fake_channel.nacked == []
    assert events == ["claim", "fetch", "embed", "retry", "ack"]


def test_provider_receives_payload_config_not_settings(
    fake_channel, repository, provider, settings, method, valid_body
):
    assert settings.embedding.dimensions == 384
    repository.claim_result = ClaimResult(True, False, 1, dict(VALID_PAYLOAD))

    process_message(
        fake_channel, method(21), None, valid_body, repository, settings, provider
    )

    texts, config = provider.calls[0]
    assert config.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    assert config.dimensions == 3
    assert config.version == "sentence-transformers-v1"
    assert texts == ("first", "second")
    assert fake_channel.acked == [21]
