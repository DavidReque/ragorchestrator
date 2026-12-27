from collections.abc import Mapping
from pathlib import Path

from app.parsers.base import (
    DocumentParser,
    ExtractionResult,
    PermanentProcessingError,
)
from app.parsers.docx import DocxParser
from app.parsers.html import HtmlParser
from app.parsers.ocr import OCRProvider
from app.parsers.pdf import PdfParser
from app.parsers.pptx import PptxParser
from app.parsers.text import TextParser
from app.parsers.xlsx import XlsxParser

MIME_PDF = "application/pdf"
MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_PPTX = (
    "application/vnd.openxmlformats-officedocument.presentationml.presentation"
)
MIME_HTML = "text/html"
MIME_MARKDOWN = "text/markdown"
MIME_PLAIN = "text/plain"

_EXTENSION_TO_MIME = {
    ".pdf": MIME_PDF,
    ".docx": MIME_DOCX,
    ".xlsx": MIME_XLSX,
    ".pptx": MIME_PPTX,
    ".html": MIME_HTML,
    ".htm": MIME_HTML,
    ".md": MIME_MARKDOWN,
    ".markdown": MIME_MARKDOWN,
    ".txt": MIME_PLAIN,
}


def normalize_content_type(content_type: str | None) -> str:
    if not content_type:
        return ""
    return content_type.split(";", 1)[0].strip().lower()


class ParserRouter:
    def __init__(self, parsers: Mapping[str, DocumentParser]) -> None:
        self._parsers = {
            mime.strip().lower(): parser for mime, parser in parsers.items()
        }

    def parse(self, path: Path, content_type: str | None = None) -> ExtractionResult:
        normalized = normalize_content_type(content_type)
        if not normalized:
            normalized = _EXTENSION_TO_MIME.get(Path(path).suffix.lower(), "")
        parser = self._parsers.get(normalized)
        if parser is None:
            label = content_type if content_type else Path(path).suffix or "unknown"
            raise PermanentProcessingError(f"unsupported content type: {label}")
        return parser.parse(path)


def build_router(ocr_provider: OCRProvider | None = None) -> ParserRouter:
    return ParserRouter(
        {
            MIME_PDF: PdfParser(ocr_provider=ocr_provider),
            MIME_DOCX: DocxParser(),
            MIME_XLSX: XlsxParser(),
            MIME_PPTX: PptxParser(),
            MIME_HTML: HtmlParser(),
            MIME_MARKDOWN: TextParser(),
            MIME_PLAIN: TextParser(),
        }
    )


_DEFAULT_ROUTER = build_router()


def default_router() -> ParserRouter:
    return build_router()


def extract_document(
    path: Path, content_type: str | None = None
) -> ExtractionResult:
    return _DEFAULT_ROUTER.parse(path, content_type)
