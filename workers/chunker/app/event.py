from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError


class ChunkEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID


class EmbedEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID


def build_embed_event(
    task_id: UUID, document_id: UUID, tenant_id: UUID
) -> EmbedEvent:
    return EmbedEvent(
        event_type="document.embed",
        version=1,
        task_id=task_id,
        document_id=document_id,
        tenant_id=tenant_id,
    )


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
