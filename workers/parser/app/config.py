import os
import re
from dataclasses import dataclass
from pathlib import Path

from rag_worker_shared.config import (
    DEFAULT_RABBITMQ_EXCHANGE,
    DEFAULT_RABBITMQ_URL,
    ChunkingConfig,
    parse_int_env,
    require_env,
)

__all__ = ["ChunkingConfig", "OCRConfig", "Settings"]

_OCR_LANGS_RE = re.compile(r"^[A-Za-z0-9_]+(\+[A-Za-z0-9_]+)*$")
_TRUE_VALUES = frozenset({"true", "1", "yes"})
_FALSE_VALUES = frozenset({"false", "0", "no"})


@dataclass(frozen=True)
class OCRConfig:
    enabled: bool = False
    engine: str = "tesseract"
    languages: str = "eng+spa"
    dpi: int = 200
    max_pages_per_doc: int = 20
    page_timeout_seconds: int = 15
    doc_timeout_seconds: int = 240

    @classmethod
    def from_env(cls) -> "OCRConfig":
        raw_enabled = os.getenv("OCR_ENABLED", "false").strip().lower()
        if raw_enabled in _TRUE_VALUES:
            enabled = True
        elif raw_enabled in _FALSE_VALUES:
            enabled = False
        else:
            raise ValueError(
                "OCR_ENABLED must be a boolean (true/false, 1/0, yes/no)"
            )

        engine = os.getenv("OCR_ENGINE", "tesseract").strip().lower()
        if engine != "tesseract":
            raise ValueError("OCR_ENGINE must be 'tesseract'")

        languages = os.getenv("OCR_LANGUAGES", "eng+spa")
        if not (1 <= len(languages) <= 64) or _OCR_LANGS_RE.fullmatch(languages) is None:
            raise ValueError(
                "OCR_LANGUAGES must be 1..64 chars matching lang[+lang...]"
            )

        dpi = parse_int_env(
            "OCR_DPI",
            200,
            min_value=72,
            max_value=400,
            error_message="OCR_DPI must be an integer from 72 to 400",
        )
        max_pages_per_doc = parse_int_env(
            "OCR_MAX_PAGES_PER_DOC",
            20,
            min_value=1,
            max_value=500,
            error_message="OCR_MAX_PAGES_PER_DOC must be an integer from 1 to 500",
        )
        page_timeout_seconds = parse_int_env(
            "OCR_PAGE_TIMEOUT_SECONDS",
            15,
            min_value=1,
            max_value=120,
            error_message="OCR_PAGE_TIMEOUT_SECONDS must be an integer from 1 to 120",
        )
        doc_timeout_seconds = parse_int_env(
            "OCR_DOC_TIMEOUT_SECONDS",
            240,
            min_value=10,
            max_value=1800,
            error_message="OCR_DOC_TIMEOUT_SECONDS must be an integer from 10 to 1800",
        )
        if doc_timeout_seconds < page_timeout_seconds:
            raise ValueError(
                "OCR_DOC_TIMEOUT_SECONDS must be >= OCR_PAGE_TIMEOUT_SECONDS"
            )

        return cls(
            enabled=enabled,
            engine=engine,
            languages=languages,
            dpi=dpi,
            max_pages_per_doc=max_pages_per_doc,
            page_timeout_seconds=page_timeout_seconds,
            doc_timeout_seconds=doc_timeout_seconds,
        )


@dataclass(frozen=True)
class Settings:
    database_url: str
    rabbitmq_url: str
    rabbitmq_exchange: str
    rabbitmq_queue: str
    rabbitmq_routing_key: str
    upload_dir: Path
    parser_max_attempts: int
    parser_version: str
    chunking: ChunkingConfig
    ocr: OCRConfig = OCRConfig()

    @classmethod
    def from_env(cls) -> "Settings":
        database_url = require_env("DATABASE_URL")

        upload_dir_value = require_env("UPLOAD_DIR")
        upload_dir = Path(upload_dir_value).resolve(strict=False)
        if not upload_dir.is_dir():
            raise ValueError("UPLOAD_DIR must be an existing directory")

        parser_max_attempts = parse_int_env(
            "PARSER_MAX_ATTEMPTS",
            3,
            min_value=1,
            max_value=100,
            error_message="PARSER_MAX_ATTEMPTS must be an integer from 1 to 100",
        )

        return cls(
            database_url=database_url,
            rabbitmq_url=os.getenv("RABBITMQ_URL", DEFAULT_RABBITMQ_URL),
            rabbitmq_exchange=os.getenv(
                "RABBITMQ_EXCHANGE", DEFAULT_RABBITMQ_EXCHANGE
            ),
            rabbitmq_queue=os.getenv("RABBITMQ_QUEUE", "document-processing"),
            rabbitmq_routing_key=os.getenv(
                "RABBITMQ_ROUTING_KEY", "document.process"
            ),
            upload_dir=upload_dir,
            parser_max_attempts=parser_max_attempts,
            parser_version=os.getenv("PARSER_VERSION", "parser-v2"),
            chunking=ChunkingConfig.from_env(),
            ocr=OCRConfig.from_env(),
        )
