import logging
from typing import Any

from rag_worker_shared.worker_utils import (
    fail_and_ack_or_requeue,
    log_event,
    log_failure,
    retry_or_ack_or_requeue,
)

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
    fail_and_ack_or_requeue(
        channel,
        method,
        repository,
        event,
        message,
        logger=logger,
        stage_label="embed",
    )


def _retry_or_ack_or_requeue(
    channel, method, repository, settings, event, message, error: Any
) -> None:
    retry_or_ack_or_requeue(
        channel,
        method,
        repository,
        settings.embedder_max_attempts,
        event,
        message,
        error,
        logger=logger,
        stage_label="embed",
    )


def _log_event(message: str, event: EmbedEvent) -> None:
    log_event(logger, message, event)


def _log_failure(message: str, event: EmbedEvent, error: Exception) -> None:
    log_failure(logger, message, event, error)
