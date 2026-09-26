from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError


class ProcessEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID
    storage_path: str


def parse_event(body: bytes) -> ProcessEvent:
    try:
        event = ProcessEvent.model_validate_json(body)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid process event: {exc}") from exc

    if event.event_type != "document.process":
        raise ValueError(f"unexpected event type {event.event_type}")
    if event.version != 1:
        raise ValueError(f"unsupported event version {event.version}")

    return event


class ChunkEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID


def build_chunk_event(
    task_id: UUID, document_id: UUID, tenant_id: UUID
) -> ChunkEvent:
    return ChunkEvent(
        event_type="document.chunk",
        version=1,
        task_id=task_id,
        document_id=document_id,
        tenant_id=tenant_id,
    )
