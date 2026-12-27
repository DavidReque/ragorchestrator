from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.exc import PackageNotFoundError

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


class PptxParser:
    def __init__(self, max_chars: int | None = None) -> None:
        self._max_chars = max_chars

    def parse(self, path: Path) -> ExtractionResult:
        validate_ooxml_archive(path)
        try:
            presentation = Presentation(str(path))
            if len(presentation.slides) == 0:
                raise PermanentProcessingError(
                    "invalid PPTX: presentation has no slides"
                )

            limit = MAX_EXTRACTED_CHARS if self._max_chars is None else self._max_chars
            total_chars = 0
            pages: list[PageResult] = []
            for slide_index, slide in enumerate(presentation.slides, start=1):
                blocks: list[str] = []
                title_shape = slide.shapes.title
                unit_label = (
                    normalize_newlines(title_shape.text).strip()
                    if title_shape is not None and title_shape.has_text_frame
                    else ""
                )
                if unit_label:
                    blocks.append(f"# {unit_label}")

                has_tables = False
                for shape in slide.shapes:
                    if title_shape is not None and shape._element is title_shape._element:
                        continue
                    if shape.has_table:
                        rows = [
                            [cell.text for cell in row.cells]
                            for row in shape.table.rows
                        ]
                        rendered = render_markdown_table(rows)
                        if rendered:
                            has_tables = True
                            blocks.append(rendered)
                    elif shape.has_text_frame:
                        body_text = normalize_newlines(shape.text_frame.text).strip()
                        if body_text:
                            blocks.append(body_text)

                if slide.has_notes_slide:
                    notes_frame = slide.notes_slide.notes_text_frame
                    notes_text = (
                        normalize_newlines(notes_frame.text).strip()
                        if notes_frame is not None
                        else ""
                    )
                    if notes_text:
                        blocks.append(f"## Notes\n\n{notes_text}")

                text = "\n\n".join(blocks)
                total_chars += len(text)
                enforce_char_budget(total_chars, limit)
                metadata: dict[str, Any] = {
                    "dialect": MARKDOWN_DIALECT,
                    "unit_type": "slide",
                    "char_count": len(text),
                    "has_tables": has_tables,
                    "low_text_signal": False,
                }
                if unit_label:
                    metadata["unit_label"] = unit_label
                pages.append(
                    PageResult(
                        page_number=slide_index,
                        text_content=text,
                        metadata=metadata,
                    )
                )

            return ExtractionResult(metadata={}, pages=tuple(pages))
        except PermanentProcessingError:
            raise
        except (
            PackageNotFoundError,
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
        ) as exc:
            raise PermanentProcessingError(f"invalid PPTX: {exc}") from exc
