import logging
from typing import Any

from .config import EmbeddingConfig
from .event import EmbedEvent, parse_event
from .provider import EmbeddedChunk, ProviderError, validate_embeddings


logger = logging.getLogger(__name__)


def process_message(
    channel,
    method,
    properties,
    body,
    repository,
    settings,
    provider,
) -> None:
    try:
        event = parse_event(body)
    except ValueError:
        logger.warning("rejecting invalid embed event")
        channel.basic_reject(delivery_tag=method.delivery_tag, requeue=False)
        return

    _log_event("processing embed event", event)

    try:
        claim = repository.claim_task(event)
    except Exception as exc:
        _log_failure("could not claim embedding task", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if not claim.claimed:
        if claim.terminal or claim.payload is None:
            channel.basic_ack(delivery_tag=method.delivery_tag)
        else:
            channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    try:
        config = EmbeddingConfig.from_payload(claim.payload)
    except ValueError as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return

    try:
        chunks = repository.fetch_chunks(event)
    except ValueError as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    if not chunks:
        try:
            repository.complete_task(event, (), config)
        except Exception as exc:
            _retry_or_ack_or_requeue(
                channel, method, repository, settings, event, str(exc), exc
            )
            return
        _log_event("completed embed event", event)
        channel.basic_ack(delivery_tag=method.delivery_tag)
        return

    texts = tuple(chunk.text_content for chunk in chunks)

    try:
        vectors = provider.embed(texts, config)
        validate_embeddings(vectors, len(texts), config.dimensions)
    except (ValueError, ProviderError) as exc:
        _fail_and_ack_or_requeue(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    embeddings = tuple(
        EmbeddedChunk(
            chunk_index=chunk.chunk_index,
            content_hash=chunk.content_hash,
            vector=vector,
        )
        for chunk, vector in zip(chunks, vectors)
    )

    try:
        repository.complete_task(event, embeddings, config)
    except Exception as exc:
        _retry_or_ack_or_requeue(
            channel, method, repository, settings, event, str(exc), exc
        )
        return

    _log_event("completed embed event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)


def _fail_and_ack_or_requeue(channel, method, repository, event, message) -> None:
    try:
        repository.fail_task(event, message)
    except Exception as exc:
        _log_failure("could not record permanent embed failure", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    channel.basic_ack(delivery_tag=method.delivery_tag)


def _retry_or_ack_or_requeue(
    channel, method, repository, settings, event, message, error: Any
) -> None:
    _log_failure("embed attempt failed", event, error)
    try:
        requeue = repository.retry_or_fail(
            event, message, settings.embedder_max_attempts
        )
    except Exception as exc:
        _log_failure("could not record embed retry", event, exc)
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
        return

    if requeue:
        channel.basic_nack(delivery_tag=method.delivery_tag, requeue=True)
    else:
        channel.basic_ack(delivery_tag=method.delivery_tag)


def _log_event(message: str, event: EmbedEvent) -> None:
    logger.info(
        "%s task_id=%s document_id=%s tenant_id=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
    )


def _log_failure(message: str, event: EmbedEvent, error: Exception) -> None:
    logger.warning(
        "%s task_id=%s document_id=%s tenant_id=%s error_type=%s",
        message,
        event.task_id,
        event.document_id,
        event.tenant_id,
        type(error).__name__,
    )
