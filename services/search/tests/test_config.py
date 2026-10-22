import pytest

from app.config import Settings


SETTING_NAMES = (
    "DATABASE_URL",
    "SEARCH_HTTP_ADDR",
    "EMBEDDING_MODEL",
    "EMBEDDING_DIMENSIONS",
    "EMBEDDER_VERSION",
    "SENTENCE_TRANSFORMERS_HOME",
)


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in SETTING_NAMES:
        monkeypatch.delenv(name, raising=False)


def test_settings_use_phase_4_defaults(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")

    settings = Settings.from_env()

    assert settings.database_url == "postgres://db/rag"
    assert settings.http_addr == ":8090"
    assert settings.embedding.model_name == "sentence-transformers/all-MiniLM-L6-v2"
    assert settings.embedding.dimensions == 384
    assert settings.embedding.version == "sentence-transformers-v1"
    assert settings.sentence_transformers_home == "/opt/model-cache"


def test_database_url_is_required():
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["", "   "])
def test_database_url_must_not_be_blank(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", value)

    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings.from_env()


@pytest.mark.parametrize("value", ["383", "385", "0", "not-a-number"])
def test_embedding_dimensions_must_be_384(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("EMBEDDING_DIMENSIONS", value)

    with pytest.raises(ValueError, match="EMBEDDING_DIMENSIONS"):
        Settings.from_env()


@pytest.mark.parametrize("name", ["EMBEDDING_MODEL", "EMBEDDER_VERSION"])
@pytest.mark.parametrize("value", ["", "   "])
def test_model_and_version_must_not_be_blank(monkeypatch, name, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=name):
        Settings.from_env()


@pytest.mark.parametrize("value", ["", "   "])
def test_http_addr_must_not_be_blank(monkeypatch, value):
    monkeypatch.setenv("DATABASE_URL", "postgres://db/rag")
    monkeypatch.setenv("SEARCH_HTTP_ADDR", value)

    with pytest.raises(ValueError, match="SEARCH_HTTP_ADDR"):
        Settings.from_env()
