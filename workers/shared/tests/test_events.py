import json
from uuid import UUID, uuid4

import pytest

from rag_worker_shared.events import TaskEvent, build_task_event, parse_task_event


class SampleEvent(TaskEvent):
    pass


TASK_ID = UUID("11111111-1111-4111-8111-111111111111")
DOCUMENT_ID = UUID("22222222-2222-4222-8222-222222222222")
TENANT_ID = UUID("33333333-3333-4333-8333-333333333333")


def _valid_payload(**overrides):
    payload = {
        "event_type": "document.sample",
        "version": 1,
        "task_id": str(TASK_ID),
        "document_id": str(DOCUMENT_ID),
        "tenant_id": str(TENANT_ID),
    }
    payload.update(overrides)
    return json.dumps(payload).encode("utf-8")


def test_parse_task_event_accepts_valid_payload():
    event = parse_task_event(
        _valid_payload(), SampleEvent, "document.sample", "sample"
    )
    assert isinstance(event, SampleEvent)
    assert event.event_type == "document.sample"
    assert event.version == 1
    assert event.task_id == TASK_ID
    assert event.document_id == DOCUMENT_ID
    assert event.tenant_id == TENANT_ID


@pytest.mark.parametrize(
    ("body", "match"),
    [
        (b"{not-json", "invalid sample event"),
        (_valid_payload(extra="nope"), "invalid sample event"),
        (_valid_payload(version="1"), "invalid sample event"),
        (_valid_payload(event_type="document.other"), "unexpected event type"),
        (_valid_payload(version=2), "unsupported event version"),
    ],
)
def test_parse_task_event_rejects_invalid_inputs(body, match):
    with pytest.raises(ValueError, match=match):
        parse_task_event(body, SampleEvent, "document.sample", "sample")


def test_build_task_event_creates_subclass_instance():
    tid, did, tenid = uuid4(), uuid4(), uuid4()
    event = build_task_event(SampleEvent, "document.sample", tid, did, tenid)
    assert type(event) is SampleEvent
    assert event.event_type == "document.sample"
    assert event.version == 1
    assert event.task_id == tid
    assert event.document_id == did
    assert event.tenant_id == tenid
