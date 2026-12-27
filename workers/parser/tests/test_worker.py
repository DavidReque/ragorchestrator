import json
import logging
from types import SimpleNamespace
from uuid import UUID

import pytest

from app.config import ChunkingConfig, Settings
from app.extractor import ExtractionResult, PageResult, PermanentProcessingError
from app.repository import ClaimResult
from app.worker import process_message


TASK_ID = UUID("11111111-1111-4111-8111-111111111111")
DOCUMENT_ID = UUID("22222222-2222-4222-8222-222222222222")
TENANT_ID = UUID("33333333-3333-4333-8333-333333333333")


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
        self.retry_result = False
        self.claim_error = None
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
        return ClaimResult(True, False, event.storage_path, 1, "application/pdf")

    def complete_task(self, event, result, parser_version, chunking):
        self.events.append("complete")
        self.calls.append("complete")
        if self.complete_error:
            raise self.complete_error

    def fail_task(self, event, message):
        self.events.append("fail")
        self.calls.append("fail")
        if self.fail_error:
            raise self.fail_error

    def retry_or_fail(self, event, message, max_attempts):
        self.events.append("retry")
        self.calls.append("retry")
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
def settings(tmp_path):
    return Settings(
        database_url="postgres://db/rag",
        rabbitmq_url="amqp://rabbit",
        rabbitmq_exchange="events",
        rabbitmq_queue="processing",
        rabbitmq_routing_key="document.process",
        upload_dir=tmp_path,
        parser_max_attempts=3,
        parser_version="test-parser",
        chunking=ChunkingConfig(
            size_chars=4000, overlap_chars=400, version="chars-v1"
        ),
    )


@pytest.fixture
def valid_body(tmp_path):
    path = tmp_path / "document.pdf"
    path.write_bytes(b"pdf")
    return json.dumps(
        {
            "event_type": "document.process",
            "version": 1,
            "task_id": str(TASK_ID),
            "document_id": str(DOCUMENT_ID),
            "tenant_id": str(TENANT_ID),
            "storage_path": str(path),
        }
    ).encode()


@pytest.fixture
def method():
    return lambda delivery_tag: SimpleNamespace(delivery_tag=delivery_tag)


@pytest.fixture
def extraction():
    return ExtractionResult(
        metadata={"title": "Example"},
        pages=(PageResult(1, "text", {"char_count": 4}),),
    )


def invalid_pdf(_path, _content_type):
    raise PermanentProcessingError("invalid PDF")


def unexpected_failure(_path, _content_type):
    raise RuntimeError("temporary extraction failure")


def test_invalid_event_is_rejected_without_requeue(
    fake_channel, repository, settings, method
):
    process_message(fake_channel, method(7), None, b"{}", repository, settings)

    assert fake_channel.rejected == [(7, False)]
    assert not fake_channel.acked
    assert repository.calls == []


def test_success_acks_only_after_completion(
    fake_channel,
    repository,
    settings,
    method,
    valid_body,
    extraction,
    events,
    caplog,
):
    caplog.set_level(logging.INFO, logger="app.worker")

    process_message(
        fake_channel,
        method(8),
        None,
        valid_body,
        repository,
        settings,
        extractor=lambda _path, _content_type: extraction,
    )

    assert repository.calls == ["claim", "complete"]
    assert fake_channel.acked == [8]
    assert events == ["claim", "complete", "ack"]
    assert "completed process event" in caplog.text


def test_permanent_extraction_failure_records_failure_and_acks(
    fake_channel, repository, settings, method, valid_body, events
):
    process_message(
        fake_channel,
        method(9),
        None,
        valid_body,
        repository,
        settings,
        extractor=invalid_pdf,
    )

    assert repository.calls == ["claim", "fail"]
    assert fake_channel.acked == [9]
    assert events == ["claim", "fail", "ack"]


def test_transient_failure_requeues(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.retry_result = True

    process_message(
        fake_channel,
        method(10),
        None,
        valid_body,
        repository,
        settings,
        extractor=unexpected_failure,
    )

    assert repository.calls == ["claim", "retry"]
    assert fake_channel.nacked == [(10, True)]
    assert events == ["claim", "retry", "nack"]


@pytest.mark.parametrize(
    "claim_result",
    [
        ClaimResult(False, True, "/ignored.pdf", 2),
        ClaimResult(False, False, None, 0),
    ],
)
def test_duplicate_or_missing_task_is_acknowledged(
    fake_channel, repository, settings, method, valid_body, claim_result
):
    repository.claim_result = claim_result

    process_message(fake_channel, method(11), None, valid_body, repository, settings)

    assert fake_channel.acked == [11]
    assert fake_channel.nacked == []
    assert repository.calls == ["claim"]


def test_processing_task_is_reclaimed_and_completed_before_ack(
    fake_channel, repository, settings, method, valid_body, extraction, events, tmp_path
):
    repository.claim_result = ClaimResult(
        True, False, str(tmp_path / "document.pdf"), 2
    )

    process_message(
        fake_channel,
        method(19),
        None,
        valid_body,
        repository,
        settings,
        extractor=lambda _path, _content_type: extraction,
    )

    assert repository.calls == ["claim", "complete"]
    assert fake_channel.acked == [19]
    assert events == ["claim", "complete", "ack"]


def test_pending_nonclaimable_task_with_storage_path_requeues(
    fake_channel, repository, settings, method, valid_body, events
):
    repository.claim_result = ClaimResult(
        False, False, "/uploads/pending.pdf", 2
    )

    process_message(fake_channel, method(20), None, valid_body, repository, settings)

    assert fake_channel.nacked == [(20, True)]
    assert fake_channel.acked == []
    assert events == ["claim", "nack"]


def test_repository_failure_before_claim_requeues(
    fake_channel, repository, settings, method, valid_body
):
    repository.claim_error = RuntimeError("database unavailable")

    process_message(fake_channel, method(12), None, valid_body, repository, settings)

    assert fake_channel.nacked == [(12, True)]
    assert not fake_channel.acked


def test_max_attempt_failure_acks_after_retry_or_fail(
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
        extractor=unexpected_failure,
    )

    assert repository.calls == ["claim", "retry"]
    assert fake_channel.acked == [13]
    assert fake_channel.nacked == []
    assert events == ["claim", "retry", "ack"]


def test_storage_path_mismatch_is_permanently_failed(
    fake_channel, repository, settings, method, valid_body, tmp_path
):
    repository.claim_result = ClaimResult(
        True, False, str(tmp_path / "different.pdf"), 1
    )

    process_message(fake_channel, method(14), None, valid_body, repository, settings)

    assert repository.calls == ["claim", "fail"]
    assert fake_channel.acked == [14]


def test_invalid_storage_path_is_permanently_failed(
    fake_channel, repository, settings, method, valid_body, tmp_path
):
    outside = tmp_path.parent / "outside.pdf"
    payload = json.loads(valid_body)
    payload["storage_path"] = str(outside)
    repository.claim_result = ClaimResult(True, False, str(outside), 1)

    process_message(
        fake_channel,
        method(15),
        None,
        json.dumps(payload).encode(),
        repository,
        settings,
        extractor=lambda _path, _content_type: None,
    )

    assert repository.calls == ["claim", "fail"]
    assert fake_channel.acked == [15]


def test_failure_recording_error_requeues(
    fake_channel, repository, settings, method, valid_body
):
    repository.fail_error = RuntimeError("database unavailable")

    process_message(
        fake_channel,
        method(16),
        None,
        valid_body,
        repository,
        settings,
        extractor=invalid_pdf,
    )

    assert fake_channel.nacked == [(16, True)]
    assert not fake_channel.acked


def test_retry_recording_error_requeues(
    fake_channel, repository, settings, method, valid_body
):
    repository.retry_error = RuntimeError("database unavailable")

    process_message(
        fake_channel,
        method(17),
        None,
        valid_body,
        repository,
        settings,
        extractor=unexpected_failure,
    )

    assert fake_channel.nacked == [(17, True)]
    assert not fake_channel.acked


def test_completion_error_is_retried_before_broker_decision(
    fake_channel, repository, settings, method, valid_body, extraction, events
):
    repository.complete_error = RuntimeError("database unavailable")
    repository.retry_result = True

    process_message(
        fake_channel,
        method(18),
        None,
        valid_body,
        repository,
        settings,
        extractor=lambda _path, _content_type: extraction,
    )

    assert repository.calls == ["claim", "complete", "retry"]
    assert fake_channel.nacked == [(18, True)]
    assert events == ["claim", "complete", "retry", "nack"]


def test_worker_passes_claimed_content_type_to_extractor(
    fake_channel, repository, settings, method, valid_body, extraction, tmp_path
):
    captured = []
    storage_path = str(tmp_path / "document.pdf")
    repository.claim_result = ClaimResult(
        True, False, storage_path, 1, "text/markdown"
    )

    def fake_extractor(path, content_type):
        captured.append((path, content_type))
        return extraction

    process_message(
        fake_channel,
        method(21),
        None,
        valid_body,
        repository,
        settings,
        extractor=fake_extractor,
    )

    assert len(captured) == 1
    assert captured[0][1] == "text/markdown"
    assert fake_channel.acked == [21]
