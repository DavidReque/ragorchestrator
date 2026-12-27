from pathlib import Path

from app.parsers.base import (
    MARKDOWN_DIALECT,
    MAX_EXTRACTED_CHARS,
    ExtractionResult,
    PageResult,
    enforce_char_budget,
    read_utf8_text,
)


class TextParser:
    def __init__(self, max_chars: int | None = None) -> None:
        self._max_chars = max_chars

    def parse(self, path: Path) -> ExtractionResult:
        text = read_utf8_text(path, label="text file")
        limit = MAX_EXTRACTED_CHARS if self._max_chars is None else self._max_chars
        enforce_char_budget(len(text), limit)
        return ExtractionResult(
            metadata={},
            pages=(
                PageResult(
                    page_number=1,
                    text_content=text,
                    metadata={
                        "dialect": MARKDOWN_DIALECT,
                        "unit_type": "document",
                        "char_count": len(text),
                        "has_tables": False,
                        "low_text_signal": False,
                    },
                ),
            ),
        )
