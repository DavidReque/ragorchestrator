import logging
from typing import Any

from .events import TaskEvent


def log_event(logger: logging.Logger, message: str, event: TaskEvent) -> None:
    logger.info(
        "%s task_id=%s document_id=%s tenant_id=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
    )


def log_failure(
    logger: logging.Logger, message: str, event: TaskEvent, error: Exception
) -> None:
    logger.warning(
        "%s task_id=%s document_id=%s tenant_id=%s error_type=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
        type(error).__name__,
    )


def fail_and_ack_or_requeue(
    channel: Any,
    method: Any,
    repository: Any,
    event: TaskEvent,
    message: str,
    *,
    logger: logging.Logger,
    stage_label: str,
) -> None:
    try:
        repository.fail_task(event, message)
    except Exception as exc:
        log_failure(
            logger,
            f"could not record permanent {stage_label} failure",
            event,
            exc,
        )
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    channel.basic_ack(delivery_tag=method.delivery_tag)


def retry_or_ack_or_requeue(
    channel: Any,
    method: Any,
    repository: Any,
    max_attempts: int,
    event: TaskEvent,
    message: str,
    error: Any,
    *,
    logger: logging.Logger,
    stage_label: str,
) -> None:
    log_failure(logger, f"{stage_label} attempt failed", event, error)
    try:
        requeue = repository.retry_or_fail(event, message, max_attempts)
    except Exception as exc:
        log_failure(
            logger,
            f"could not record {stage_label} retry",
            event,
            exc,
        )
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if requeue:
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    else:
        channel.basic_ack(delivery_tag=method.delivery_tag)


class StageReporter:
    def __init__(self, logger: logging.Logger, stage_label: str) -> None:
        self._logger = logger
        self._stage_label = stage_label

    def event(self, message: str, event: TaskEvent) -> None:
        log_event(self._logger, message, event)

    def failure(self, message: str, event: TaskEvent, error: Exception) -> None:
        log_failure(self._logger, message, event, error)

    def fail(
        self,
        channel: Any,
        method: Any,
        repository: Any,
        event: TaskEvent,
        message: str,
    ) -> None:
        fail_and_ack_or_requeue(
            channel,
            method,
            repository,
            event,
            message,
            logger=self._logger,
            stage_label=self._stage_label,
        )

    def retry(
        self,
        channel: Any,
        method: Any,
        repository: Any,
        max_attempts: int,
        event: TaskEvent,
        message: str,
        error: Any,
    ) -> None:
        retry_or_ack_or_requeue(
            channel,
            method,
            repository,
            max_attempts,
            event,
            message,
            error,
            logger=self._logger,
            stage_label=self._stage_label,
        )
