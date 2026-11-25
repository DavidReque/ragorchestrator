from uuid import UUID

from rag_worker_shared.events import TaskEvent, build_task_event, parse_task_event


class ChunkEvent(TaskEvent):
    pass


class EmbedEvent(TaskEvent):
    pass


def build_embed_event(
    task_id: UUID, document_id: UUID, tenant_id: UUID
) -> EmbedEvent:
    return build_task_event(
        EmbedEvent, "document.embed", task_id, document_id, tenant_id
    )


def parse_event(body: bytes) -> ChunkEvent:
    return parse_task_event(body, ChunkEvent, "document.chunk", "chunk")
