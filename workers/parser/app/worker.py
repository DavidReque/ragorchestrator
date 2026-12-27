import logging
from collections.abc import Callable
from pathlib import Path

from rag_worker_shared.worker_utils import StageReporter

from .event import parse_event
from .extractor import (
    ExtractionResult,
    PermanentProcessingError,
    extract_document,
    resolve_storage_path,
)


logger = logging.getLogger(__name__)
_reporter = StageReporter(logger, "processing")


def process_message(
    channel,
    method,
    properties,
    body,
    repository,
    settings,
    extractor: Callable[[Path, str | None], ExtractionResult] = extract_document,
) -> None:
    try:
        event = parse_event(body)
    except ValueError:
        logger.warning("rejecting invalid process event")
        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
        return

    _reporter.event("processing process event", event)

    try:
        claim = repository.claim_task(event)
    except Exception as exc:
        _reporter.failure("could not claim processing task", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if not claim.claimed:
        if claim.terminal or claim.storage_path is None:
            channel.basic_ack(delivery_tag=method.delivery_tag)
        else:
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if claim.storage_path != event.storage_path:
        _reporter.fail(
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
        _reporter.fail(channel, method, repository, event, str(exc))
        return

    try:
        result = extractor(path, claim.content_type)
    except PermanentProcessingError as exc:
        _reporter.fail(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.parser_max_attempts, event, str(exc), exc
        )
        return

    try:
        repository.complete_task(
            event, result, settings.parser_version, settings.chunking
        )
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.parser_max_attempts, event, str(exc), exc
        )
        return

    _reporter.event("completed process event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)
