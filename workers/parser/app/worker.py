import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from rag_worker_shared.worker_utils import (
    fail_and_ack_or_requeue,
    log_event,
    log_failure,
    retry_or_ack_or_requeue,
)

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
        repository.complete_task(
            event, result, settings.parser_version, settings.chunking
        )
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    _log_event("completed process event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)


def _fail_and_ack_or_requeue(channel, method, repository, event, message) -> None:
    fail_and_ack_or_requeue(
        channel,
        method,
        repository,
        event,
        message,
        logger=logger,
        stage_label="processing",
    )


def _retry_or_ack_or_requeue(
    channel, method, repository, settings, event, message, error: Any
) -> None:
    retry_or_ack_or_requeue(
        channel,
        method,
        repository,
        settings.parser_max_attempts,
        event,
        message,
        error,
        logger=logger,
        stage_label="processing",
    )


def _log_event(message: str, event: ProcessEvent) -> None:
    log_event(logger, message, event)


def _log_failure(message: str, event: ProcessEvent, error: Exception) -> None:
    log_failure(logger, message, event, error)
