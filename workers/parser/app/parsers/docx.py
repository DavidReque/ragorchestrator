from pathlib import Path

import docx
from docx.opc.exceptions import PackageNotFoundError
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.parsers.base import (
    MARKDOWN_DIALECT,
    MAX_EXTRACTED_CHARS,
    ExtractionResult,
    PageResult,
    PermanentProcessingError,
    enforce_char_budget,
    normalize_newlines,
    render_markdown_table,
)
from app.parsers.ooxml import validate_ooxml_archive

_HEADING_PREFIXES = {f"Heading {level}": "#" * level for level in range(1, 7)}


class DocxParser:
    def __init__(self, max_chars: int | None = None) -> None:
        self._max_chars = max_chars

    def parse(self, path: Path) -> ExtractionResult:
        validate_ooxml_archive(path)
        try:
            document = docx.Document(str(path))
            blocks: list[str] = []
            has_tables = False

            for child in document.element.body.iterchildren():
                local_name = child.tag.rsplit("}", 1)[-1]
                if local_name == "p":
                    paragraph = Paragraph(child, document)
                    text = normalize_newlines(paragraph.text).strip()
                    if not text:
                        continue
                    style_name = paragraph.style.name if paragraph.style else ""
                    prefix = _HEADING_PREFIXES.get(style_name or "")
                    blocks.append(f"{prefix} {text}" if prefix else text)
                elif local_name == "tbl":
                    table = Table(child, document)
                    rows = [[cell.text for cell in row.cells] for row in table.rows]
                    rendered = render_markdown_table(rows)
                    if rendered:
                        has_tables = True
                        blocks.append(rendered)

            text = "\n\n".join(blocks)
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
                            "has_tables": has_tables,
                            "low_text_signal": False,
                        },
                    ),
                ),
            )
        except PermanentProcessingError:
            raise
        except (
            PackageNotFoundError,
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
        ) as exc:
            raise PermanentProcessingError(f"invalid DOCX: {exc}") from exc
