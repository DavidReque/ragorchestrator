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
