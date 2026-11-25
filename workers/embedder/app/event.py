from rag_worker_shared.events import TaskEvent, parse_task_event


class EmbedEvent(TaskEvent):
    pass


def parse_event(body: bytes) -> EmbedEvent:
    return parse_task_event(body, EmbedEvent, "document.embed", "embed")
