from dataclasses import dataclass
from pathlib import Path
from typing import Any

import fitz


class PermanentProcessingError(Exception):
    """An extraction failure that should not be retried."""


@dataclass(frozen=True)
class PageResult:
    page_number: int
    text_content: str
    metadata: dict[str, Any]


@dataclass(frozen=True)
class ExtractionResult:
    metadata: dict[str, Any]
    pages: tuple[PageResult, ...]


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
    document = None
    try:
        if not Path(path).is_file():
            raise PermanentProcessingError("could not read PDF: path is not a file")
        document = fitz.open(path)
        metadata = {
            key: value
            for key, value in (document.metadata or {}).items()
            if isinstance(value, str)
        }
        pages = []
        for page_index, page in enumerate(document, start=1):
            text = page.get_text()
            pages.append(
                PageResult(
                    page_number=page_index,
                    text_content=text,
                    metadata={
                        "width": float(page.rect.width),
                        "height": float(page.rect.height),
                        "rotation": int(page.rotation),
                        "char_count": len(text),
                    },
                )
            )
        return ExtractionResult(metadata=metadata, pages=tuple(pages))
    except PermanentProcessingError:
        raise
    except fitz.FileDataError as exc:
        raise PermanentProcessingError(f"invalid PDF: {exc}") from exc
    except (OSError, ValueError, RuntimeError) as exc:
        raise PermanentProcessingError(f"could not read PDF: {exc}") from exc
    finally:
        if document is not None:
            document.close()
