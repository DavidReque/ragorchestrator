import json
from uuid import UUID

import pytest

from app.main import parse_event


TASK_ID = "11111111-1111-4111-8111-111111111111"
DOCUMENT_ID = "22222222-2222-4222-8222-222222222222"
TENANT_ID = "33333333-3333-4333-8333-333333333333"


def valid_event_json(*, version=1, event_type="document.process") -> bytes:
    return json.dumps(
        {
            "event_type": event_type,
            "version": version,
            "task_id": TASK_ID,
            "document_id": DOCUMENT_ID,
            "tenant_id": TENANT_ID,
            "storage_path": "/var/lib/rag/uploads/example.pdf",
        }
    ).encode()


def test_parse_event_accepts_document_process_v1():
    event = parse_event(valid_event_json())

    assert event.event_type == "document.process"
    assert event.version == 1
    assert event.task_id == UUID(TASK_ID)
    assert event.document_id == UUID(DOCUMENT_ID)
    assert event.tenant_id == UUID(TENANT_ID)
    assert event.storage_path == "/var/lib/rag/uploads/example.pdf"


def test_parse_event_rejects_missing_fields():
    payload = json.loads(valid_event_json())
    del payload["storage_path"]

    with pytest.raises(ValueError, match="invalid process event"):
        parse_event(json.dumps(payload).encode())


def test_parse_event_rejects_wrong_event_type():
    with pytest.raises(ValueError, match="unexpected event type"):
        parse_event(valid_event_json(event_type="document.created"))


def test_parse_event_rejects_unknown_version():
    with pytest.raises(ValueError, match="unsupported event version"):
        parse_event(valid_event_json(version=2))


def test_parse_event_rejects_invalid_json():
    with pytest.raises(ValueError, match="invalid process event"):
        parse_event(b"not-json")


def test_parse_event_rejects_invalid_field_type():
    payload = json.loads(valid_event_json())
    payload["task_id"] = "not-a-uuid"

    with pytest.raises(ValueError, match="invalid process event"):
        parse_event(json.dumps(payload).encode())


def test_parse_event_rejects_extra_fields():
    payload = json.loads(valid_event_json())
    payload["unexpected"] = "value"

    with pytest.raises(ValueError, match="invalid process event"):
        parse_event(json.dumps(payload).encode())
