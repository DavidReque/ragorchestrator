import json
from uuid import UUID, uuid4

import pytest

from app.event import EmbedEvent, build_embed_event, parse_event

TASK_ID = "11111111-1111-4111-8111-111111111111"
DOCUMENT_ID = "22222222-2222-4222-8222-222222222222"
TENANT_ID = "33333333-3333-4333-8333-333333333333"


def valid_event_json(*, event_type="document.chunk", version=1) -> bytes:
    return json.dumps(
        {
            "event_type": event_type,
            "version": version,
            "task_id": TASK_ID,
            "document_id": DOCUMENT_ID,
            "tenant_id": TENANT_ID,
        }
    ).encode()


def test_parse_event_accepts_document_chunk_v1():
    event = parse_event(valid_event_json())

    assert event.event_type == "document.chunk"
    assert event.version == 1
    assert event.task_id == UUID(TASK_ID)
    assert event.document_id == UUID(DOCUMENT_ID)
    assert event.tenant_id == UUID(TENANT_ID)


def test_parse_event_rejects_invalid_json():
    with pytest.raises(ValueError, match="invalid chunk event"):
        parse_event(b"not-json")


def test_parse_event_rejects_extra_fields():
    payload = json.loads(valid_event_json())
    payload["unexpected"] = "value"

    with pytest.raises(ValueError, match="invalid chunk event"):
        parse_event(json.dumps(payload).encode())


def test_parse_event_rejects_invalid_uuid():
    payload = json.loads(valid_event_json())
    payload["task_id"] = "not-a-uuid"

    with pytest.raises(ValueError, match="invalid chunk event"):
        parse_event(json.dumps(payload).encode())


def test_parse_event_rejects_wrong_event_type():
    with pytest.raises(ValueError, match="unexpected event type"):
        parse_event(valid_event_json(event_type="document.process"))


def test_parse_event_rejects_wrong_version():
    with pytest.raises(ValueError, match="unsupported event version"):
        parse_event(valid_event_json(version=2))


def test_embed_event_serialization_uses_stable_keys():
    event = EmbedEvent(
        event_type="document.embed",
        version=1,
        task_id=UUID(TASK_ID),
        document_id=UUID(DOCUMENT_ID),
        tenant_id=UUID(TENANT_ID),
    )

    assert json.loads(event.model_dump_json()) == {
        "event_type": "document.embed",
        "version": 1,
        "task_id": TASK_ID,
        "document_id": DOCUMENT_ID,
        "tenant_id": TENANT_ID,
    }


def test_build_embed_event_uses_embed_type_and_version_1():
    task_id = uuid4()
    document_id = uuid4()
    tenant_id = uuid4()

    event = build_embed_event(task_id, document_id, tenant_id)

    assert event.event_type == "document.embed"
    assert event.version == 1
    assert event.task_id == task_id
    assert event.document_id == document_id
    assert event.tenant_id == tenant_id
