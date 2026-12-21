import logging
from types import SimpleNamespace
from uuid import UUID

from rag_worker_shared.events import TaskEvent
from rag_worker_shared.worker_utils import (
    StageReporter,
    fail_and_ack_or_requeue,
    log_event,
    log_failure,
    retry_or_ack_or_requeue,
)


def _event():
    return TaskEvent(
        event_type="document.sample",
        version=1,
        task_id=UUID("11111111-1111-4111-8111-111111111111"),
        document_id=UUID("22222222-2222-4222-8222-222222222222"),
        tenant_id=UUID("33333333-3333-4333-8333-333333333333"),
    )


class FakeChannel:
    def __init__(self):
        self.acked = []
        self.nacked = []

    def basic_ack(self, *, delivery_tag):
        self.acked.append(delivery_tag)

    def basic_nack(self, *, delivery_tag, requeue):
        self.nacked.append((delivery_tag, requeue))


class FakeRepo:
    def __init__(self, *, fail_exc=None, retry_result=False, retry_exc=None):
        self.fail_exc = fail_exc
        self.retry_result = retry_result
        self.retry_exc = retry_exc
        self.calls = []

    def fail_task(self, event, message):
        self.calls.append(("fail", event, message))
        if self.fail_exc:
            raise self.fail_exc

    def retry_or_fail(self, event, message, max_attempts):
        self.calls.append(("retry", event, message, max_attempts))
        if self.retry_exc:
            raise self.retry_exc
        return self.retry_result


def test_log_helpers_emit_expected_fields(caplog):
    test_logger = logging.getLogger("test.worker_utils")
    event = _event()
    with caplog.at_level(logging.INFO):
        log_event(test_logger, "processing sample event", event)
        log_failure(test_logger, "sample attempt failed", event, RuntimeError("boom"))

    assert "processing sample event task_id=" in caplog.text
    assert "sample attempt failed task_id=" in caplog.text
    assert "error_type=RuntimeError" in caplog.text


def test_fail_and_ack_or_requeue():
    method = SimpleNamespace(delivery_tag=7)
    event = _event()
    test_logger = logging.getLogger("test.worker_utils")

    ch_ok = FakeChannel()
    repo_ok = FakeRepo()
    fail_and_ack_or_requeue(
        ch_ok, method, repo_ok, event, "bad input", logger=test_logger, stage_label="chunking"
    )
    assert ch_ok.acked == [7]
    assert ch_ok.nacked == []

    ch_err = FakeChannel()
    repo_err = FakeRepo(fail_exc=RuntimeError("db down"))
    fail_and_ack_or_requeue(
        ch_err, method, repo_err, event, "bad input", logger=test_logger, stage_label="chunking"
    )
    assert ch_err.acked == []
    assert ch_err.nacked == [(7, True)]


def test_retry_or_ack_or_requeue():
    method = SimpleNamespace(delivery_tag=9)
    event = _event()
    test_logger = logging.getLogger("test.worker_utils")
    err = RuntimeError("transient")

    ch_requeue = FakeChannel()
    retry_or_ack_or_requeue(
        ch_requeue,
        method,
        FakeRepo(retry_result=True),
        3,
        event,
        "transient",
        err,
        logger=test_logger,
        stage_label="embed",
    )
    assert ch_requeue.nacked == [(9, True)]
    assert ch_requeue.acked == []

    ch_ack = FakeChannel()
    retry_or_ack_or_requeue(
        ch_ack,
        method,
        FakeRepo(retry_result=False),
        3,
        event,
        "transient",
        err,
        logger=test_logger,
        stage_label="embed",
    )
    assert ch_ack.acked == [9]
    assert ch_ack.nacked == []

    ch_exc = FakeChannel()
    retry_or_ack_or_requeue(
        ch_exc,
        method,
        FakeRepo(retry_exc=RuntimeError("db down")),
        3,
        event,
        "transient",
        err,
        logger=test_logger,
        stage_label="embed",
    )
    assert ch_exc.nacked == [(9, True)]
    assert ch_exc.acked == []


def test_stage_reporter_fail_acks_after_recording_failure():
    method = SimpleNamespace(delivery_tag=11)
    event = _event()
    channel = FakeChannel()
    repo = FakeRepo()
    reporter = StageReporter(logging.getLogger("test.worker_utils"), "chunking")

    reporter.fail(channel, method, repo, event, "invalid chunk")

    assert repo.calls == [("fail", event, "invalid chunk")]
    assert channel.acked == [11]
    assert channel.nacked == []


def test_stage_reporter_retry_nacks_when_repository_requests_requeue():
    method = SimpleNamespace(delivery_tag=12)
    event = _event()
    channel = FakeChannel()
    repo = FakeRepo(retry_result=True)
    reporter = StageReporter(logging.getLogger("test.worker_utils"), "embed")

    reporter.retry(channel, method, repo, 4, event, "transient", RuntimeError("boom"))

    assert repo.calls == [("retry", event, "transient", 4)]
    assert channel.nacked == [(12, True)]
    assert channel.acked == []


def test_stage_reporter_event_logs_ids_without_payload(caplog):
    event = _event()
    reporter = StageReporter(logging.getLogger("test.worker_utils"), "processing")

    with caplog.at_level(logging.INFO):
        reporter.event("processing process event", event)
        reporter.failure("could not claim processing task", event, RuntimeError("secret payload"))

    assert f"task_id={event.task_id}" in caplog.text
    assert f"document_id={event.document_id}" in caplog.text
    assert f"tenant_id={event.tenant_id}" in caplog.text
    assert "error_type=RuntimeError" in caplog.text
    assert "secret payload" not in caplog.text
