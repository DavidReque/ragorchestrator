import logging

import pytest

from rag_worker_shared.runner import run_rabbitmq_consumer


def test_run_rabbitmq_consumer_topology_and_cleanup_order():
    events = []

    class FakeRepo:
        def close(self):
            events.append("repository.close")

    class FakeChannel:
        def exchange_declare(self, **kwargs):
            events.append(("exchange_declare", kwargs))

        def queue_declare(self, **kwargs):
            events.append(("queue_declare", kwargs))

        def queue_bind(self, **kwargs):
            events.append(("queue_bind", kwargs))

        def basic_qos(self, **kwargs):
            events.append(("basic_qos", kwargs))

        def basic_consume(self, **kwargs):
            events.append(("basic_consume", kwargs))

        def start_consuming(self):
            raise KeyboardInterrupt

        def close(self):
            events.append("channel.close")

    class FakeConnection:
        def channel(self):
            return FakeChannel()

        def close(self):
            events.append("connection.close")

    class FakePika:
        @staticmethod
        def URLParameters(url):
            events.append(("url_parameters", url))
            return url

        @staticmethod
        def BlockingConnection(params):
            events.append(("connection", params))
            return FakeConnection()

    callback = object()
    run_rabbitmq_consumer(
        pika_module=FakePika,
        rabbitmq_url="amqp://rabbit",
        exchange="rag.events",
        queue="document-chunking",
        routing_key="document.chunk",
        callback=callback,
        repository=FakeRepo(),
        worker_name="chunker",
        logger=logging.getLogger("test.runner"),
    )

    assert ("url_parameters", "amqp://rabbit") in events
    assert (
        "exchange_declare",
        {"exchange": "rag.events", "exchange_type": "direct", "durable": True},
    ) in events
    assert ("queue_declare", {"queue": "document-chunking", "durable": True}) in events
    assert (
        "queue_bind",
        {
            "queue": "document-chunking",
            "exchange": "rag.events",
            "routing_key": "document.chunk",
        },
    ) in events
    assert ("basic_qos", {"prefetch_count": 1}) in events
    assert (
        "basic_consume",
        {
            "queue": "document-chunking",
            "on_message_callback": callback,
            "auto_ack": False,
        },
    ) in events
    assert events[-3:] == ["channel.close", "connection.close", "repository.close"]


def test_run_rabbitmq_consumer_closes_connection_and_repo_when_channel_close_fails():
    events = []

    class FakeRepo:
        def close(self):
            events.append("repository.close")

    class FakeChannel:
        def exchange_declare(self, **kwargs):
            pass

        def queue_declare(self, **kwargs):
            pass

        def queue_bind(self, **kwargs):
            pass

        def basic_qos(self, **kwargs):
            pass

        def basic_consume(self, **kwargs):
            pass

        def start_consuming(self):
            raise RuntimeError("consume error")

        def close(self):
            events.append("channel.close")
            raise RuntimeError("channel close error")

    class FakeConnection:
        def channel(self):
            return FakeChannel()

        def close(self):
            events.append("connection.close")

    class FakePika:
        @staticmethod
        def URLParameters(url):
            return url

        @staticmethod
        def BlockingConnection(params):
            return FakeConnection()

    with pytest.raises(RuntimeError, match="channel close error"):
        run_rabbitmq_consumer(
            pika_module=FakePika,
            rabbitmq_url="amqp://rabbit",
            exchange="rag.events",
            queue="q",
            routing_key="k",
            callback=object(),
            repository=FakeRepo(),
            worker_name="chunker",
            logger=logging.getLogger("test.runner"),
        )

    assert events == ["channel.close", "connection.close", "repository.close"]


def _make_keepalive_fakes(events, on_deliver):
    class FakeRepo:
        def close(self):
            events.append("repository.close")

    class FakeChannel:
        def exchange_declare(self, **kwargs):
            pass

        def queue_declare(self, **kwargs):
            pass

        def queue_bind(self, **kwargs):
            pass

        def basic_qos(self, **kwargs):
            pass

        def basic_consume(self, **kwargs):
            self._cb = kwargs["on_message_callback"]

        def basic_ack(self, **kwargs):
            import threading

            events.append(("basic_ack", threading.get_ident(), kwargs))

        def basic_nack(self, **kwargs):
            import threading

            events.append(("basic_nack", threading.get_ident(), kwargs))

        def basic_reject(self, **kwargs):
            import threading

            events.append(("basic_reject", threading.get_ident(), kwargs))

        def start_consuming(self):
            on_deliver(self, self._cb)

        def close(self):
            events.append("channel.close")

    class FakeConnection:
        def channel(self):
            return FakeChannel()

        def process_data_events(self, *, time_limit=0):
            import threading
            import time

            events.append(("process_data_events", threading.get_ident(), time_limit))
            time.sleep(time_limit)

        def close(self):
            events.append("connection.close")

    class FakePika:
        @staticmethod
        def URLParameters(url):
            return url

        @staticmethod
        def BlockingConnection(params):
            return FakeConnection()

    return FakePika, FakeRepo()


def test_runner_heartbeat_keepalive_pumps_data_events_and_replays_ack_on_main_thread():
    import threading
    import time

    main_tid = threading.get_ident()
    events = []

    def slow_callback(channel, method, _properties, _body):
        events.append(("callback_start", threading.get_ident()))
        time.sleep(0.06)
        channel.basic_ack(delivery_tag=method)
        events.append(("callback_end", threading.get_ident()))

    pika_mod, repo = _make_keepalive_fakes(
        events, lambda ch, cb: cb(ch, 42, None, b"payload")
    )
    run_rabbitmq_consumer(
        pika_module=pika_mod,
        rabbitmq_url="amqp://rabbit",
        exchange="rag.events",
        queue="document-processing",
        routing_key="document.process",
        callback=slow_callback,
        repository=repo,
        worker_name="parser",
        logger=logging.getLogger("test.runner"),
        heartbeat_keepalive=True,
        keepalive_interval_seconds=0.01,
    )

    pumps = [e for e in events if e[0] == "process_data_events"]
    assert len(pumps) >= 1
    assert all(e[1] == main_tid for e in pumps)

    cb_start = next(e for e in events if e[0] == "callback_start")
    assert cb_start[1] != main_tid

    cb_end_idx = next(i for i, e in enumerate(events) if e[0] == "callback_end")
    ack_idx = next(i for i, e in enumerate(events) if e[0] == "basic_ack")
    assert ack_idx > cb_end_idx
    assert events[ack_idx] == ("basic_ack", main_tid, {"delivery_tag": 42})
    assert events[-3:] == ["channel.close", "connection.close", "repository.close"]


def test_runner_heartbeat_keepalive_replays_nack_and_reject_and_propagates_errors():
    import threading

    main_tid = threading.get_ident()

    for decision_method, kwargs in (
        ("basic_nack", {"delivery_tag": 7, "requeue": True}),
        ("basic_reject", {"delivery_tag": 8, "requeue": False}),
    ):
        events = []

        def callback(channel, _method, _properties, _body, m=decision_method, kw=kwargs):
            getattr(channel, m)(**kw)

        pika_mod, repo = _make_keepalive_fakes(
            events, lambda ch, cb: cb(ch, 1, None, b"payload")
        )
        run_rabbitmq_consumer(
            pika_module=pika_mod,
            rabbitmq_url="amqp://rabbit",
            exchange="rag.events",
            queue="q",
            routing_key="k",
            callback=callback,
            repository=repo,
            worker_name="parser",
            logger=logging.getLogger("test.runner"),
            heartbeat_keepalive=True,
            keepalive_interval_seconds=0.01,
        )
        assert (decision_method, main_tid, kwargs) in events
        assert events[-3:] == ["channel.close", "connection.close", "repository.close"]

    error_events = []

    def failing_callback(_channel, _method, _properties, _body):
        raise RuntimeError("boom in worker thread")

    pika_mod, repo = _make_keepalive_fakes(
        error_events, lambda ch, cb: cb(ch, 9, None, b"payload")
    )
    with pytest.raises(RuntimeError, match="boom in worker thread"):
        run_rabbitmq_consumer(
            pika_module=pika_mod,
            rabbitmq_url="amqp://rabbit",
            exchange="rag.events",
            queue="q",
            routing_key="k",
            callback=failing_callback,
            repository=repo,
            worker_name="parser",
            logger=logging.getLogger("test.runner"),
            heartbeat_keepalive=True,
            keepalive_interval_seconds=0.01,
        )
    assert error_events[-3:] == ["channel.close", "connection.close", "repository.close"]
