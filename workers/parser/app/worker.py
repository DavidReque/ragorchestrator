import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .event import ProcessEvent, parse_event
from .extractor import (
    ExtractionResult,
    PermanentProcessingError,
    extract_pdf,
    resolve_storage_path,
)


logger = logging.getLogger(__name__)


def process_message(
    channel,
    method,
    properties,
    body,
    repository,
    settings,
    extractor: Callable[[Path], ExtractionResult] = extract_pdf,
) -> None:
    try:
        event = parse_event(body)
    except ValueError:
        logger.warning("rejecting invalid process event")
        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
        return

    _log_event("processing process event", event)

    try:
        claim = repository.claim_task(event)
    except Exception as exc:
        _log_failure("could not claim processing task", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if not claim.claimed:
        if claim.terminal or claim.storage_path is None:
            channel.basic_ack(delivery_tag=method.delivery_tag)
        else:
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if claim.storage_path != event.storage_path:
        _fail_and_ack_or_requeue(
            channel,
            method,
            repository,
            event,
            "event storage path does not match document storage path",
        )
        return

    try:
        path = resolve_storage_path(settings.upload_dir, claim.storage_path)
    except ValueError as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return

    try:
        result = extractor(path)
    except PermanentProcessingError as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    try:
        repository.complete_task(event, result, settings.parser_version, settings.chunking)
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    _log_event("completed process event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)


def _fail_and_ack_or_requeue(channel, method, repository, event, message) -> None:
    try:
        repository.fail_task(event, message)
    except Exception as exc:
        _log_failure("could not record permanent processing failure", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    channel.basic_ack(delivery_tag=method.delivery_tag)


def _retry_or_ack_or_requeue(
    channel, method, repository, settings, event, message, error: Any
) -> None:
    _log_failure("processing attempt failed", event, error)
    try:
        requeue = repository.retry_or_fail(
            event, message, settings.parser_max_attempts
        )
    except Exception as exc:
        _log_failure("could not record processing retry", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if requeue:
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    else:
        channel.basic_ack(delivery_tag=method.delivery_tag)


def _log_event(message: str, event: ProcessEvent) -> None:
    logger.info(
        "%s task_id=%s document_id=%s tenant_id=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
    )


def _log_failure(message: str, event: ProcessEvent, error: Exception) -> None:
    logger.warning(
        "%s task_id=%s document_id=%s tenant_id=%s error_type=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
        type(error).__name__,
    )
