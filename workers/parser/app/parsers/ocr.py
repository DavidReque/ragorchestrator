from __future__ import annotations

import os
import shutil
import subprocess
from typing import TYPE_CHECKING, Protocol

from app.parsers.base import PermanentProcessingError

if TYPE_CHECKING:
    from app.config import OCRConfig


class OCRProvider(Protocol):
    @property
    def enabled(self) -> bool: ...

    @property
    def engine_name(self) -> str: ...

    @property
    def dpi(self) -> int: ...

    @property
    def max_pages_per_doc(self) -> int: ...

    @property
    def page_timeout_seconds(self) -> int: ...

    @property
    def doc_timeout_seconds(self) -> int: ...

    def extract_text(
        self, image_png: bytes, *, timeout_seconds: float | None = None
    ) -> str: ...


class NoopOCRProvider:
    @property
    def enabled(self) -> bool:
        return False

    @property
    def engine_name(self) -> str:
        return "none"

    @property
    def dpi(self) -> int:
        return 200

    @property
    def max_pages_per_doc(self) -> int:
        return 0

    @property
    def page_timeout_seconds(self) -> int:
        return 15

    @property
    def doc_timeout_seconds(self) -> int:
        return 240

    def extract_text(
        self, image_png: bytes, *, timeout_seconds: float | None = None
    ) -> str:
        return ""


class TesseractOCRProvider:
    def __init__(
        self,
        languages: str,
        dpi: int,
        max_pages_per_doc: int,
        page_timeout_seconds: int,
        doc_timeout_seconds: int = 240,
        binary: str = "tesseract",
    ) -> None:
        self._languages = languages
        self._dpi = dpi
        self._max_pages_per_doc = max_pages_per_doc
        self._page_timeout_seconds = page_timeout_seconds
        self._doc_timeout_seconds = doc_timeout_seconds
        self._binary = binary

    @property
    def enabled(self) -> bool:
        return True

    @property
    def engine_name(self) -> str:
        return "tesseract"

    @property
    def dpi(self) -> int:
        return self._dpi

    @property
    def max_pages_per_doc(self) -> int:
        return self._max_pages_per_doc

    @property
    def page_timeout_seconds(self) -> int:
        return self._page_timeout_seconds

    @property
    def doc_timeout_seconds(self) -> int:
        return self._doc_timeout_seconds

    def validate_runtime(self) -> None:
        if shutil.which(self._binary) is None:
            raise ValueError(
                "OCR_ENABLED=true requires the tesseract binary; use workers/parser/Dockerfile.ocr"
            )
        try:
            result = subprocess.run(
                [self._binary, "--list-langs"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"failed to query tesseract languages: {exc}") from exc
        if result.returncode != 0:
            raise ValueError(
                f"tesseract --list-langs failed with exit code {result.returncode}"
            )
        available = {
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip()
            and not line.strip().lower().startswith("list of available languages")
        }
        missing = [
            lang for lang in self._languages.split("+") if lang not in available
        ]
        if missing:
            raise ValueError(f"missing tesseract language data: {', '.join(missing)}")

    def extract_text(
        self, image_png: bytes, *, timeout_seconds: float | None = None
    ) -> str:
        effective_timeout = (
            float(self._page_timeout_seconds)
            if timeout_seconds is None
            else min(float(self._page_timeout_seconds), float(timeout_seconds))
        )
        if effective_timeout <= 0:
            raise PermanentProcessingError("OCR document timeout exceeded")

        cmd = [
            self._binary,
            "stdin",
            "stdout",
            "-l",
            self._languages,
            "--dpi",
            str(self._dpi),
            "--psm",
            "3",
        ]
        env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
        try:
            result = subprocess.run(
                cmd,
                input=image_png,
                capture_output=True,
                timeout=effective_timeout,
                env=env,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise PermanentProcessingError(
                f"OCR timed out after {effective_timeout:.1f}s"
            ) from exc
        except OSError as exc:
            raise PermanentProcessingError(f"OCR failed: {exc}") from exc

        if result.returncode != 0:
            stderr_snippet = result.stderr.decode("utf-8", errors="replace").strip()[:200]
            raise PermanentProcessingError(
                f"OCR failed with exit code {result.returncode}: {stderr_snippet}"
            )
        return result.stdout.decode("utf-8", errors="replace")


def build_ocr_provider(config: OCRConfig, *, validate: bool = True) -> OCRProvider:
    if not config.enabled:
        return NoopOCRProvider()
    provider = TesseractOCRProvider(
        languages=config.languages,
        dpi=config.dpi,
        max_pages_per_doc=config.max_pages_per_doc,
        page_timeout_seconds=config.page_timeout_seconds,
        doc_timeout_seconds=config.doc_timeout_seconds,
    )
    if validate:
        provider.validate_runtime()
    return provider
