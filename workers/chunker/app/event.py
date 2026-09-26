from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError


class ChunkEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID


def parse_event(body: bytes) -> ChunkEvent:
    try:
        event = ChunkEvent.model_validate_json(body)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid chunk event: {exc}") from exc

    if event.event_type != "document.chunk":
        raise ValueError(f"unexpected event type {event.event_type}")
    if event.version != 1:
        raise ValueError(f"unsupported event version {event.version}")

    return event
