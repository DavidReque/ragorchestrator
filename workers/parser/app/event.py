from uuid import UUID

from rag_worker_shared.events import TaskEvent, build_task_event, parse_task_event


class ProcessEvent(TaskEvent):
    storage_path: str


class ChunkEvent(TaskEvent):
    pass


def parse_event(body: bytes) -> ProcessEvent:
    return parse_task_event(body, ProcessEvent, "document.process", "process")


def build_chunk_event(
    task_id: UUID, document_id: UUID, tenant_id: UUID
) -> ChunkEvent:
    return build_task_event(
        ChunkEvent, "document.chunk", task_id, document_id, tenant_id
    )
