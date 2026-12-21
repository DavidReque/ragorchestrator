import logging
from collections.abc import Callable

from rag_worker_shared.worker_utils import StageReporter

from .chunker import chunk_pages
from .config import ChunkingConfig
from .event import parse_event


logger = logging.getLogger(__name__)
_reporter = StageReporter(logger, "chunking")


def process_message(
    channel,
    method,
    properties,
    body,
    repository,
    settings,
    chunker: Callable[..., tuple] = chunk_pages,
) -> None:
    try:
        event = parse_event(body)
    except ValueError:
        logger.warning("rejecting invalid chunk event")
        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
        return

    _reporter.event("processing chunk event", event)

    try:
        claim = repository.claim_task(event)
    except Exception as exc:
        _reporter.failure("could not claim chunking task", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if not claim.claimed:
        if claim.terminal or claim.payload is None:
            channel.basic_ack(delivery_tag=method.delivery_tag)
        else:
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    try:
        config = ChunkingConfig.from_payload(claim.payload)
    except ValueError as exc:
        _reporter.fail(channel, method, repository, event, str(exc))
        return

    try:
        pages = repository.fetch_pages(event)
    except ValueError as exc:
        _reporter.fail(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.chunker_max_attempts, event, str(exc), exc
        )
        return

    if not pages:
        _reporter.fail(
            channel,
            method,
            repository,
            event,
            "no pages available for chunking",
        )
        return

    try:
        chunks = chunker(
            pages, config.size_chars, config.overlap_chars, config.version
        )
    except ValueError as exc:
        _reporter.fail(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.chunker_max_attempts, event, str(exc), exc
        )
        return

    try:
        repository.complete_task(event, chunks, settings.embedding)
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.chunker_max_attempts, event, str(exc), exc
        )
        return

    _reporter.event("completed chunk event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)
