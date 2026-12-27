import json
from uuid import UUID

import pytest

from app.config import OCRConfig, Settings
from app.event import build_chunk_event, ChunkEvent, parse_event
from pydantic import ValidationError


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


def test_settings_from_env_uses_parser_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))

    settings = Settings.from_env()

    assert settings.database_url == "postgres://db/rag"
    assert settings.rabbitmq_url == "amqp://rag:rag@rabbitmq:5672/"
    assert settings.rabbitmq_exchange == "rag.events"
    assert settings.rabbitmq_queue == "document-processing"
    assert settings.rabbitmq_routing_key == "document.process"
    assert settings.upload_dir == tmp_path.resolve()
    assert settings.parser_max_attempts == 3
    assert settings.parser_version == "parser-v2"
    assert settings.chunking.version == "structure-v1"
    assert settings.ocr == OCRConfig()


def test_settings_rejects_non_positive_max_attempts(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("PARSER_MAX_ATTEMPTS", "0")

    with pytest.raises(ValueError, match="PARSER_MAX_ATTEMPTS"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["101", "not-an-integer"])
def test_settings_rejects_invalid_max_attempts(monkeypatch, tmp_path, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("PARSER_MAX_ATTEMPTS", value)

    with pytest.raises(ValueError, match="PARSER_MAX_ATTEMPTS"):
        Settings.from_env()


def test_settings_requires_database_url(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))

    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


def test_settings_requires_existing_upload_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path / "missing"))

    with pytest.raises(ValueError, match="UPLOAD_DIR"):
        Settings.from_env()


def test_build_chunk_event_has_strict_contract():
    event = build_chunk_event(
        UUID(TASK_ID), UUID(DOCUMENT_ID), UUID(TENANT_ID)
    )

    assert event.model_dump() == {
        "event_type": "document.chunk",
        "version": 1,
        "task_id": UUID(TASK_ID),
        "document_id": UUID(DOCUMENT_ID),
        "tenant_id": UUID(TENANT_ID),
    }


def test_chunk_event_rejects_extra_fields():
    with pytest.raises(ValidationError):
        ChunkEvent.model_validate(
            {
                "event_type": "document.chunk",
                "version": 1,
                "task_id": TASK_ID,
                "document_id": DOCUMENT_ID,
                "tenant_id": TENANT_ID,
                "unexpected": True,
            }
        )
