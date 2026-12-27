import pytest

from app import main as main_module
from app.config import ChunkingConfig, OCRConfig, Settings
from app.main import ProcessEvent, parse_event


def test_main_reexports_event_contract():
    assert ProcessEvent.__module__ == "app.event"
    assert parse_event.__module__ == "app.event"


def test_settings_from_env_uses_parser_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    for name in (
        "RABBITMQ_URL",
        "RABBITMQ_EXCHANGE",
        "RABBITMQ_QUEUE",
        "RABBITMQ_ROUTING_KEY",
        "PARSER_MAX_ATTEMPTS",
        "PARSER_VERSION",
        "OCR_ENABLED",
        "OCR_ENGINE",
        "OCR_LANGUAGES",
        "OCR_DPI",
        "OCR_MAX_PAGES_PER_DOC",
        "OCR_PAGE_TIMEOUT_SECONDS",
        "OCR_DOC_TIMEOUT_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = Settings.from_env()

    assert settings.database_url == "postgres://db/rag"
    assert settings.upload_dir == tmp_path.resolve()
    assert settings.parser_max_attempts == 3
    assert settings.parser_version == "parser-v2"
    assert settings.ocr == OCRConfig()


def test_settings_from_env_uses_chunking_defaults(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    for name in ("CHUNK_SIZE_CHARS", "CHUNK_OVERLAP_CHARS", "CHUNKER_VERSION"):
        monkeypatch.delenv(name, raising=False)

    settings = Settings.from_env()

    assert settings.chunking.size_chars == 4000
    assert settings.chunking.overlap_chars == 400
    assert settings.chunking.version == "structure-v1"


def test_settings_from_env_reads_chunking_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CHUNK_SIZE_CHARS", "1000")
    monkeypatch.setenv("CHUNK_OVERLAP_CHARS", "100")
    monkeypatch.setenv("CHUNKER_VERSION", "chars-v2")

    settings = Settings.from_env()

    assert settings.chunking.size_chars == 1000
    assert settings.chunking.overlap_chars == 100
    assert settings.chunking.version == "chars-v2"


@pytest.mark.parametrize("value", ["0", "-1", "not-an-integer"])
def test_settings_rejects_non_positive_chunk_size(monkeypatch, tmp_path, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CHUNK_SIZE_CHARS", value)

    with pytest.raises(ValueError, match="CHUNK_SIZE_CHARS"):
        Settings.from_env()


def test_settings_rejects_negative_chunk_overlap(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CHUNK_OVERLAP_CHARS", "-1")

    with pytest.raises(ValueError, match="CHUNK_OVERLAP_CHARS"):
        Settings.from_env()


@pytest.mark.parametrize(
    ("size", "overlap"),
    [("100", "100"), ("100", "150")],
)
def test_settings_rejects_overlap_gte_size(monkeypatch, tmp_path, size, overlap):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CHUNK_SIZE_CHARS", size)
    monkeypatch.setenv("CHUNK_OVERLAP_CHARS", overlap)

    with pytest.raises(ValueError, match="CHUNK_OVERLAP_CHARS"):
        Settings.from_env()


def test_settings_rejects_empty_chunker_version(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("CHUNKER_VERSION", "")

    with pytest.raises(ValueError, match="CHUNKER_VERSION"):
        Settings.from_env()


@pytest.mark.parametrize(
    ("overrides", "expected_error"),
    [
        ({"PARSER_MAX_ATTEMPTS": "invalid"}, "PARSER_MAX_ATTEMPTS"),
        ({"DATABASE_URL": None}, "DATABASE_URL"),
        ({"UPLOAD_DIR": None}, "UPLOAD_DIR"),
    ],
)
def test_invalid_configuration_fails_before_rabbitmq_connection(
    monkeypatch, tmp_path, overrides, expected_error
):
    connection_attempts = []

    class FakePika:
        class BlockingConnection:
            def __init__(self, _):
                connection_attempts.append(True)

    monkeypatch.setattr(main_module, "pika", FakePika)
    for name in ("DATABASE_URL", "UPLOAD_DIR", "PARSER_MAX_ATTEMPTS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    for name, value in overrides.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=expected_error) as error:
        main_module.main()

    assert expected_error in str(error.value)

    assert connection_attempts == []


def test_main_declares_durable_topology_and_closes_resources(monkeypatch, tmp_path):
    events = []

    settings = Settings(
        database_url="postgres://db/rag",
        rabbitmq_url="amqp://rabbit",
        rabbitmq_exchange="rag.events",
        rabbitmq_queue="document-processing",
        rabbitmq_routing_key="document.process",
        upload_dir=tmp_path,
        parser_max_attempts=3,
        parser_version="multiformat-v1",
        chunking=ChunkingConfig(
            size_chars=4000, overlap_chars=400, version="chars-v1"
        ),
    )

    class FakeRepository:
        def __init__(self, database_url, **kwargs):
            events.append(("repository", database_url, kwargs))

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

    def fake_process_message(
        channel, method, properties, body, repository, settings, extractor=None
    ):
        events.append(
            ("callback", channel, method, properties, body, repository, settings)
        )

    monkeypatch.setattr(main_module, "pika", FakePika)
    monkeypatch.setattr(main_module, "ProcessingRepository", FakeRepository)
    monkeypatch.setattr(main_module, "process_message", fake_process_message)
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls: settings))

    main_module.main()

    assert (
        "repository",
        "postgres://db/rag",
        {"max_attempts": 3},
    ) in events
    assert ("url_parameters", "amqp://rabbit") in events
    assert (
        "exchange_declare",
        {"exchange": "rag.events", "exchange_type": "direct", "durable": True},
    ) in events
    assert ("queue_declare", {"queue": "document-processing", "durable": True}) in events
    assert (
        "queue_bind",
        {
            "queue": "document-processing",
            "exchange": "rag.events",
            "routing_key": "document.process",
        },
    ) in events
    assert ("basic_qos", {"prefetch_count": 1}) in events
    consume = next(item for item in events if item[0] == "basic_consume")
    assert consume[1]["queue"] == "document-processing"
    assert consume[1]["auto_ack"] is False
    callback = next(item for item in events if item[0] == "callback")
    assert callback[1:5] == ("channel", "method", "properties", b"body")
    assert callback[6] is settings
    assert events[-3:] == ["channel.close", "connection.close", "repository.close"]


def test_main_fails_fast_when_ocr_enabled_without_tesseract_before_rabbitmq_connection(
    monkeypatch, tmp_path
):
    connection_attempts = []

    class FakePika:
        class BlockingConnection:
            def __init__(self, _):
                connection_attempts.append(True)

    monkeypatch.setattr(main_module, "pika", FakePika)
    monkeypatch.setattr("app.parsers.ocr.shutil.which", lambda _bin: None)
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    monkeypatch.setenv("OCR_ENABLED", "true")

    with pytest.raises(ValueError, match="Dockerfile.ocr"):
        main_module.main()

    assert connection_attempts == []


@pytest.mark.parametrize("ocr_enabled", [True, False])
def test_main_wires_ocr_router_and_heartbeat_keepalive_when_ocr_enabled(
    monkeypatch, tmp_path, ocr_enabled
):
    recorded = {}
    fake_provider = object()

    class FakeRouter:
        def parse(self, _path, _content_type):
            return None

    fake_router = FakeRouter()
    settings = Settings(
        database_url="postgres://db/rag",
        rabbitmq_url="amqp://rabbit",
        rabbitmq_exchange="rag.events",
        rabbitmq_queue="document-processing",
        rabbitmq_routing_key="document.process",
        upload_dir=tmp_path,
        parser_max_attempts=3,
        parser_version="parser-v2-ocr" if ocr_enabled else "parser-v2",
        chunking=ChunkingConfig(
            size_chars=4000, overlap_chars=400, version="structure-v1"
        ),
        ocr=OCRConfig(enabled=ocr_enabled),
    )

    class FakeRepository:
        def __init__(self, _database_url, **_kwargs):
            pass

        def close(self):
            pass

    def fake_build_ocr_provider(config, *, validate=True):
        recorded["ocr_config"] = config
        recorded["validate"] = validate
        return fake_provider

    def fake_build_router(*, ocr_provider=None):
        recorded["router_provider"] = ocr_provider
        return fake_router

    def fake_run_rabbitmq_consumer(**kwargs):
        recorded["consumer_kwargs"] = kwargs

    monkeypatch.setattr(main_module, "pika", object())
    monkeypatch.setattr(main_module, "ProcessingRepository", FakeRepository)
    monkeypatch.setattr(Settings, "from_env", classmethod(lambda cls: settings))
    monkeypatch.setattr(main_module, "build_ocr_provider", fake_build_ocr_provider)
    monkeypatch.setattr(main_module, "build_router", fake_build_router)
    monkeypatch.setattr(
        main_module, "run_rabbitmq_consumer", fake_run_rabbitmq_consumer
    )

    main_module.main()

    assert recorded["ocr_config"] == settings.ocr
    assert recorded["validate"] is True
    assert recorded["router_provider"] is fake_provider
    assert recorded["consumer_kwargs"]["heartbeat_keepalive"] is ocr_enabled
    assert recorded["consumer_kwargs"]["callback"].keywords["extractor"] == fake_router.parse
