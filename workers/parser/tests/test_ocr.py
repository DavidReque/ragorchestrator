import subprocess
from types import SimpleNamespace

import pytest

from app.config import OCRConfig
from app.parsers.base import PermanentProcessingError
from app.parsers.ocr import (
    NoopOCRProvider,
    TesseractOCRProvider,
    build_ocr_provider,
)

OCR_ENV_VARS = (
    "OCR_ENABLED",
    "OCR_ENGINE",
    "OCR_LANGUAGES",
    "OCR_DPI",
    "OCR_MAX_PAGES_PER_DOC",
    "OCR_PAGE_TIMEOUT_SECONDS",
    "OCR_DOC_TIMEOUT_SECONDS",
)


def _clear_ocr_env(monkeypatch):
    for name in OCR_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def test_ocr_config_defaults_and_boolean_parsing(monkeypatch):
    _clear_ocr_env(monkeypatch)

    cfg = OCRConfig.from_env()
    assert cfg == OCRConfig(
        enabled=False,
        engine="tesseract",
        languages="eng+spa",
        dpi=200,
        max_pages_per_doc=20,
        page_timeout_seconds=15,
        doc_timeout_seconds=240,
    )

    for raw in ("true", "TRUE", "1", "yes", " Yes "):
        monkeypatch.setenv("OCR_ENABLED", raw)
        assert OCRConfig.from_env().enabled is True

    for raw in ("false", "FALSE", "0", "no", " No "):
        monkeypatch.setenv("OCR_ENABLED", raw)
        assert OCRConfig.from_env().enabled is False

    monkeypatch.setenv("OCR_ENABLED", "maybe")
    with pytest.raises(ValueError, match="OCR_ENABLED"):
        OCRConfig.from_env()


def test_ocr_config_rejects_invalid_engine_ranges_and_cli_injection_languages(
    monkeypatch,
):
    _clear_ocr_env(monkeypatch)
    monkeypatch.setenv("OCR_ENABLED", "false")

    monkeypatch.setenv("OCR_ENGINE", "paddle")
    with pytest.raises(ValueError, match="OCR_ENGINE"):
        OCRConfig.from_env()
    monkeypatch.delenv("OCR_ENGINE")

    for bad_langs in (
        "",
        "eng --psm 6",
        "-l eng",
        "eng;rm -rf /",
        "eng+",
        "eng\n",
        "a" * 65,
    ):
        monkeypatch.setenv("OCR_LANGUAGES", bad_langs)
        with pytest.raises(ValueError, match="OCR_LANGUAGES"):
            OCRConfig.from_env()
    monkeypatch.delenv("OCR_LANGUAGES")

    bounds_cases = [
        ("OCR_DPI", "71"),
        ("OCR_DPI", "401"),
        ("OCR_MAX_PAGES_PER_DOC", "0"),
        ("OCR_MAX_PAGES_PER_DOC", "501"),
        ("OCR_PAGE_TIMEOUT_SECONDS", "0"),
        ("OCR_PAGE_TIMEOUT_SECONDS", "121"),
        ("OCR_DOC_TIMEOUT_SECONDS", "9"),
        ("OCR_DOC_TIMEOUT_SECONDS", "1801"),
    ]
    for env_name, raw_value in bounds_cases:
        monkeypatch.setenv(env_name, raw_value)
        with pytest.raises(ValueError, match=env_name):
            OCRConfig.from_env()
        monkeypatch.delenv(env_name)

    monkeypatch.setenv("OCR_PAGE_TIMEOUT_SECONDS", "30")
    monkeypatch.setenv("OCR_DOC_TIMEOUT_SECONDS", "20")
    with pytest.raises(ValueError, match="OCR_DOC_TIMEOUT_SECONDS"):
        OCRConfig.from_env()


def test_noop_ocr_provider_returns_empty_and_disabled():
    provider = NoopOCRProvider()

    assert provider.enabled is False
    assert provider.engine_name == "none"
    assert provider.extract_text(b"png") == ""


def test_tesseract_validate_runtime_fails_on_missing_binary_or_language(monkeypatch):
    provider = TesseractOCRProvider(
        languages="eng+spa",
        dpi=200,
        max_pages_per_doc=20,
        page_timeout_seconds=15,
    )

    monkeypatch.setattr("app.parsers.ocr.shutil.which", lambda _bin: None)
    with pytest.raises(ValueError, match="Dockerfile.ocr"):
        provider.validate_runtime()

    monkeypatch.setattr("app.parsers.ocr.shutil.which", lambda _bin: "/usr/bin/tesseract")
    monkeypatch.setattr(
        "app.parsers.ocr.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=0,
            stdout="List of available languages in '/usr/share/tesseract-ocr/5/tessdata/' (1):\neng\n",
            stderr="",
        ),
    )
    with pytest.raises(ValueError, match="missing tesseract language data: spa"):
        provider.validate_runtime()


def test_tesseract_extract_text_handles_success_timeout_nonzero_and_exhausted_budget(
    monkeypatch,
):
    provider = TesseractOCRProvider(
        languages="eng+spa",
        dpi=200,
        max_pages_per_doc=20,
        page_timeout_seconds=15,
    )
    calls = []

    def fake_success(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return SimpleNamespace(returncode=0, stdout=b"Recognized text", stderr=b"")

    monkeypatch.setattr("app.parsers.ocr.subprocess.run", fake_success)
    assert provider.extract_text(b"fake-png") == "Recognized text"
    assert len(calls) == 1
    cmd, kwargs = calls[0]
    assert cmd == [
        "tesseract",
        "stdin",
        "stdout",
        "-l",
        "eng+spa",
        "--dpi",
        "200",
        "--psm",
        "3",
    ]
    assert kwargs["input"] == b"fake-png"
    assert kwargs["env"]["OMP_THREAD_LIMIT"] == "1"
    assert kwargs["timeout"] == 15.0

    # Exhausted document budget must fail without spawning subprocess.
    calls.clear()
    with pytest.raises(PermanentProcessingError, match="OCR document timeout exceeded"):
        provider.extract_text(b"fake-png", timeout_seconds=0)
    assert calls == []

    def fake_timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs["timeout"])

    monkeypatch.setattr("app.parsers.ocr.subprocess.run", fake_timeout)
    with pytest.raises(PermanentProcessingError, match="OCR timed out"):
        provider.extract_text(b"fake-png")

    monkeypatch.setattr(
        "app.parsers.ocr.subprocess.run",
        lambda *args, **kwargs: SimpleNamespace(
            returncode=1, stdout=b"", stderr=b"corrupt png"
        ),
    )
    with pytest.raises(PermanentProcessingError, match="OCR failed"):
        provider.extract_text(b"fake-png")


def test_build_ocr_provider_respects_enabled_and_validate_flag(monkeypatch):
    disabled = build_ocr_provider(OCRConfig(enabled=False))
    assert isinstance(disabled, NoopOCRProvider)

    validated = []
    monkeypatch.setattr(
        TesseractOCRProvider,
        "validate_runtime",
        lambda self: validated.append(self),
    )

    unvalidated_provider = build_ocr_provider(OCRConfig(enabled=True), validate=False)
    assert isinstance(unvalidated_provider, TesseractOCRProvider)
    assert validated == []

    validated_provider = build_ocr_provider(OCRConfig(enabled=True), validate=True)
    assert isinstance(validated_provider, TesseractOCRProvider)
    assert validated == [validated_provider]
