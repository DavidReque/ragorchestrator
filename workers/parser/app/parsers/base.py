from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

MARKDOWN_DIALECT = "markdown-v1"
LOW_TEXT_CHAR_THRESHOLD = 30
MAX_EXTRACTED_CHARS = 5_000_000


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


class DocumentParser(Protocol):
    def parse(self, path: Path) -> ExtractionResult: ...


def normalize_newlines(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def escape_markdown_cell(value: str) -> str:
    return normalize_newlines(value).replace("\n", " ").replace("|", r"\|").strip()


def render_markdown_table(rows: Sequence[Sequence[str]]) -> str:
    width = max((len(row) for row in rows), default=0)
    if width == 0:
        return ""
    padded = [
        [escape_markdown_cell(cell) for cell in row] + [""] * (width - len(row))
        for row in rows
    ]
    lines = [
        "| " + " | ".join(padded[0]) + " |",
        "| " + " | ".join("---" for _ in range(width)) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in padded[1:])
    return "\n".join(lines)


def enforce_char_budget(total_chars: int, limit: int = MAX_EXTRACTED_CHARS) -> None:
    if total_chars > limit:
        raise PermanentProcessingError(
            f"extracted text exceeds character limit ({limit})"
        )


def read_utf8_text(path: Path, label: str = "file") -> str:
    target = Path(path)
    if not target.is_file():
        raise PermanentProcessingError(f"could not read {label}: path is not a file")
    try:
        raw = target.read_bytes()
    except OSError as exc:
        raise PermanentProcessingError(f"could not read {label}: {exc}") from exc
    if b"\x00" in raw:
        raise PermanentProcessingError(f"invalid {label}: contains NUL byte")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise PermanentProcessingError(f"invalid {label}: invalid UTF-8") from exc
    return normalize_newlines(text)
