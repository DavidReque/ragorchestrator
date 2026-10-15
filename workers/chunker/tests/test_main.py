import pytest

from app import main as main_module
from app.config import EmbeddingConfig, Settings
from app.main import ChunkEvent, parse_event


def test_main_reexports_event_contract():
    assert ChunkEvent.__module__ == "app.event"
    assert parse_event.__module__ == "app.event"


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"CHUNKER_MAX_ATTEMPTS": "invalid"}, "CHUNKER_MAX_ATTEMPTS"),
        ({"CHUNK_SIZE_CHARS": "0"}, "CHUNK_SIZE_CHARS"),
        ({"EMBEDDING_DIMENSIONS": "0"}, "EMBEDDING_DIMENSIONS"),
        ({"DATABASE_URL": None}, "DATABASE_URL"),
    ],
)
def test_invalid_configuration_fails_before_rabbitmq_connection(
    monkeypatch, overrides, expected_error
):
    connection_attempts = []

    class FakePika:
        class BlockingConnection:
            def __init__(self, _):
                connection_attempts.append(True)

    monkeypatch.setattr(main_module, "pika", FakePika)
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    for name in ("CHUNK_SIZE_CHARS", "CHUNKER_MAX_ATTEMPTS"):
        monkeypatch.delenv(name, raising=False)
    for name, value in overrides.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=expected_error) as error:
        main_module.main()

    assert expected_error in str(error.value)

    assert connection_attempts == []


def test_main_declares_durable_topology_and_closes_resources(monkeypatch):
    events = []
    created_repositories = []

    settings = Settings(
        database_url="postgres://db/rag",
        rabbitmq_url="amqp://rabbit",
        rabbitmq_exchange="rag.events",
        rabbitmq_queue="document-chunking",
        rabbitmq_routing_key="document.chunk",
        chunk_size_chars=4000,
        chunk_overlap_chars=400,
        chunker_max_attempts=3,
        chunker_version="chars-v1",
        embedding=EmbeddingConfig(
            model_name="sentence-transformers/all-MiniLM-L6-v2",
            dimensions=384,
            version="sentence-transformers-v1",
        ),
    )

    class FakeRepository:
        def __init__(self, database_url, **kwargs):
            events.append(("repository", database_url, kwargs))
            created_repositories.append(self)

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
            kwargs["on_message_callback"]("channel", "method", "properties", b"body")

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
        def BlockingConnection(parameters):
            events.append(("connection", parameters))
            return FakeConnection()

    def fake_process_message(channel, method, properties, body, repository, settings):
        events.append(("callback", channel, method, properties, body, repository, settings))

    monkeypatch.setattr(main_module, "pika", FakePika)
    monkeypatch.setattr(main_module, "ChunkingRepository", FakeRepository)
    monkeypatch.setattr(main_module, "process_message", fake_process_message)
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls: settings))

    main_module.main()

    assert (
        "repository",
        "postgres://db/rag",
        {"max_attempts": 3},
    ) in events
    repository_index = next(
        index for index, item in enumerate(events) if item[0] == "repository"
    )
    connection_index = next(
        index for index, item in enumerate(events) if item[0] == "connection"
    )
    assert repository_index < connection_index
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
    consume = next(item for item in events if item[0] == "basic_consume")
    assert consume[1]["queue"] == "document-chunking"
    assert consume[1]["auto_ack"] is False
    callback = next(item for item in events if item[0] == "callback")
    assert callback[1:5] == ("channel", "method", "properties", b"body")
    assert callback[5] is created_repositories[0]
    assert callback[6] is settings
    assert events[-3:] == ["channel.close", "connection.close", "repository.close"]
