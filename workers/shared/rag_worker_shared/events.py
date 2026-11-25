from uuid import UUID

from pydantic import BaseModel, ConfigDict, ValidationError


class TaskEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    event_type: str
    version: int
    task_id: UUID
    document_id: UUID
    tenant_id: UUID


def parse_task_event[T: TaskEvent](
    body: bytes,
    event_cls: type[T],
    expected_event_type: str,
    label: str,
) -> T:
    try:
        event = event_cls.model_validate_json(body)
    except (ValidationError, TypeError, ValueError) as exc:
        raise ValueError(f"invalid {label} event: {exc}") from exc

    if event.event_type != expected_event_type:
        raise ValueError(f"unexpected event type {event.event_type}")
    if event.version != 1:
        raise ValueError(f"unsupported event version {event.version}")

    return event


def build_task_event[T: TaskEvent](
    event_cls: type[T],
    event_type: str,
    task_id: UUID,
    document_id: UUID,
    tenant_id: UUID,
) -> T:
    return event_cls(
        event_type=event_type,
        version=1,
        task_id=task_id,
        document_id=document_id,
        tenant_id=tenant_id,
    )
