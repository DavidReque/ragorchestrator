import logging
import threading
from typing import Any


class _DeferredChannel:
    def __init__(self) -> None:
        self.decision: tuple[str, tuple[Any, ...], dict[str, Any]] | None = None

    def _record(
        self, method_name: str, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> None:
        if self.decision is not None:
            raise RuntimeError(f"duplicate broker decision: {method_name}")
        self.decision = (method_name, args, kwargs)

    def basic_ack(self, *args: Any, **kwargs: Any) -> None:
        self._record("basic_ack", args, kwargs)

    def basic_nack(self, *args: Any, **kwargs: Any) -> None:
        self._record("basic_nack", args, kwargs)

    def basic_reject(self, *args: Any, **kwargs: Any) -> None:
        self._record("basic_reject", args, kwargs)


def _wrap_with_heartbeat_keepalive(
    connection: Any,
    callback: Any,
    interval_seconds: float,
) -> Any:
    def wrapped(channel: Any, method: Any, properties: Any, body: Any) -> None:
        deferred = _DeferredChannel()
        captured: list[BaseException] = []

        def _run() -> None:
            try:
                callback(deferred, method, properties, body)
            except BaseException as exc:  # pragma: no cover - re-raised on main thread
                captured.append(exc)

        thread = threading.Thread(target=_run, daemon=True)
        thread.start()
        while thread.is_alive():
            connection.process_data_events(time_limit=interval_seconds)
        thread.join()
        if captured:
            raise captured[0]
        if deferred.decision is not None:
            method_name, args, kwargs = deferred.decision
            getattr(channel, method_name)(*args, **kwargs)

    return wrapped


def run_rabbitmq_consumer(
    *,
    pika_module: Any,
    rabbitmq_url: str,
    exchange: str,
    queue: str,
    routing_key: str,
    callback: Any,
    repository: Any,
    worker_name: str,
    logger: logging.Logger,
    heartbeat_keepalive: bool = False,
    keepalive_interval_seconds: float = 1.0,
) -> None:
    connection = None
    channel = None
    try:
        connection = pika_module.BlockingConnection(
            pika_module.URLParameters(rabbitmq_url)
        )
        channel = connection.channel()
        channel.exchange_declare(
            exchange=exchange,
            exchange_type="direct",
            durable=True,
        )
        channel.queue_declare(queue=queue, durable=True)
        channel.queue_bind(
            queue=queue,
            exchange=exchange,
            routing_key=routing_key,
        )
        channel.basic_qos(prefetch_count=1)
        effective_callback = (
            _wrap_with_heartbeat_keepalive(
                connection, callback, keepalive_interval_seconds
            )
            if heartbeat_keepalive
            else callback
        )
        channel.basic_consume(
            queue=queue,
            on_message_callback=effective_callback,
            auto_ack=False,
        )
        channel.start_consuming()
    except KeyboardInterrupt:
        logger.info("%s worker stopped", worker_name)
    finally:
        try:
            if channel is not None:
                channel.close()
        finally:
            try:
                if connection is not None:
                    connection.close()
            finally:
                repository.close()
