from pathlib import Path

from app.parsers.base import ExtractionResult, PageResult, PermanentProcessingError
from app.parsers.pdf import PdfParser
from app.parsers.router import extract_document

__all__ = [
    "ExtractionResult",
    "PageResult",
    "PermanentProcessingError",
    "extract_document",
    "extract_pdf",
    "resolve_storage_path",
]


def resolve_storage_path(upload_dir: Path, storage_path: str) -> Path:
    root = Path(upload_dir).resolve(strict=False)
    candidate = Path(storage_path).resolve(strict=False)

    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise ValueError("storage path is outside upload directory") from exc

    if not candidate.is_file():
        raise ValueError("storage path is not a file")

    return candidate


def extract_pdf(path: Path) -> ExtractionResult:
    return PdfParser().parse(path)
