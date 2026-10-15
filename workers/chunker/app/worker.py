import logging
from collections.abc import Callable
from typing import Any

from .chunker import chunk_pages
from .config import ChunkingConfig
from .event import ChunkEvent, parse_event


logger = logging.getLogger(__name__)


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

    _log_event("processing chunk event", event)

    try:
        claim = repository.claim_task(event)
    except Exception as exc:
        _log_failure("could not claim chunking task", event, exc)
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
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return

    try:
        pages = repository.fetch_pages(event)
    except ValueError as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    if not pages:
        _fail_and_ack_or_requeue(
            channel,
            method,
            repository,
            event,
            "no pages available for chunking",
        )
        return

    try:
        chunks = chunker(pages, config.size_chars, config.overlap_chars, config.version)
    except ValueError as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    try:
        repository.complete_task(event, chunks, settings.embedding)
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    _log_event("completed chunk event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)


def _fail_and_ack_or_requeue(channel, method, repository, event, message) -> None:
    try:
        repository.fail_task(event, message)
    except Exception as exc:
        _log_failure("could not record permanent chunking failure", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    channel.basic_ack(delivery_tag=method.delivery_tag)


def _retry_or_ack_or_requeue(
    channel, method, repository, settings, event, message, error: Any
) -> None:
    _log_failure("chunking attempt failed", event, error)
    try:
        requeue = repository.retry_or_fail(
            event, message, settings.chunker_max_attempts
        )
    except Exception as exc:
        _log_failure("could not record chunking retry", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if requeue:
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    else:
        channel.basic_ack(delivery_tag=method.delivery_tag)


def _log_event(message: str, event: ChunkEvent) -> None:
    logger.info(
        "%s task_id=%s document_id=%s tenant_id=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
    )


def _log_failure(message: str, event: ChunkEvent, error: Exception) -> None:
    logger.warning(
        "%s task_id=%s document_id=%s tenant_id=%s error_type=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
        type(error).__name__,
    )
