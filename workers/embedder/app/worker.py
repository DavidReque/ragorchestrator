import logging

from rag_worker_shared.worker_utils import StageReporter

from .config import EmbeddingConfig
from .event import parse_event
from .provider import EmbeddedChunk, ProviderError, validate_embeddings


logger = logging.getLogger(__name__)
_reporter = StageReporter(logger, "embed")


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

    _reporter.event("processing embed event", event)

    try:
        claim = repository.claim_task(event)
    except Exception as exc:
        _reporter.failure("could not claim embedding task", event, exc)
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
        _reporter.fail(channel, method, repository, event, str(exc))
        return

    try:
        chunks = repository.fetch_chunks(event)
    except ValueError as exc:
        _reporter.fail(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.embedder_max_attempts, event, str(exc), exc
        )
        return

    if not chunks:
        try:
            repository.complete_task(event, (), config)
        except Exception as exc:
            _reporter.retry(
                channel, method, repository, settings.embedder_max_attempts, event, str(exc), exc
            )
            return
        _reporter.event("completed embed event", event)
        channel.basic_ack(delivery_tag=method.delivery_tag)
        return

    texts = tuple(chunk.text_content for chunk in chunks)

    try:
        vectors = provider.embed(texts, config)
        validate_embeddings(vectors, len(texts), config.dimensions)
    except (ValueError, ProviderError) as exc:
        _reporter.fail(channel, method, repository, event, str(exc))
        return
    except Exception as exc:
        _reporter.retry(
            channel, method, repository, settings.embedder_max_attempts, event, str(exc), exc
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
        _reporter.retry(
            channel, method, repository, settings.embedder_max_attempts, event, str(exc), exc
        )
        return

    _reporter.event("completed embed event", event)
    channel.basic_ack(delivery_tag=method.delivery_tag)
