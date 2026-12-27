from pathlib import Path

import openpyxl
from openpyxl.utils.exceptions import InvalidFileException

from app.parsers.base import (
    MARKDOWN_DIALECT,
    MAX_EXTRACTED_CHARS,
    ExtractionResult,
    PageResult,
    PermanentProcessingError,
    enforce_char_budget,
    render_markdown_table,
)
from app.parsers.ooxml import validate_ooxml_archive

MAX_XLSX_SHEETS = 100
MAX_XLSX_ROWS_PER_SHEET = 10_000
MAX_XLSX_COLS = 100


class XlsxParser:
    def __init__(
        self,
        max_sheets: int = MAX_XLSX_SHEETS,
        max_rows: int = MAX_XLSX_ROWS_PER_SHEET,
        max_cols: int = MAX_XLSX_COLS,
        max_chars: int | None = None,
    ) -> None:
        self._max_sheets = max_sheets
        self._max_rows = max_rows
        self._max_cols = max_cols
        self._max_chars = max_chars

    def parse(self, path: Path) -> ExtractionResult:
        validate_ooxml_archive(path)
        workbook = None
        try:
            workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
            sheet_names = workbook.sheetnames
            if len(sheet_names) == 0:
                raise PermanentProcessingError("invalid XLSX: workbook has no sheets")
            if len(sheet_names) > self._max_sheets:
                raise PermanentProcessingError(
                    f"invalid XLSX: sheet count exceeds {self._max_sheets}"
                )

            limit = MAX_EXTRACTED_CHARS if self._max_chars is None else self._max_chars
            total_chars = 0
            pages: list[PageResult] = []
            for sheet_index, title in enumerate(sheet_names, start=1):
                sheet = workbook[title]
                rows: list[list[str]] = []
                for row_index, raw_row in enumerate(
                    sheet.iter_rows(values_only=True), start=1
                ):
                    if row_index > self._max_rows:
                        raise PermanentProcessingError(
                            f"invalid XLSX: row count exceeds {self._max_rows}"
                        )
                    if len(raw_row) > self._max_cols:
                        raise PermanentProcessingError(
                            f"invalid XLSX: column count exceeds {self._max_cols}"
                        )
                    cells = ["" if value is None else str(value) for value in raw_row]
                    while cells and cells[-1].strip() == "":
                        cells.pop()
                    if cells:
                        rows.append(cells)

                if rows:
                    text = f"# {title}\n\n{render_markdown_table(rows)}"
                    has_tables = True
                else:
                    text = ""
                    has_tables = False

                total_chars += len(text)
                enforce_char_budget(total_chars, limit)
                pages.append(
                    PageResult(
                        page_number=sheet_index,
                        text_content=text,
                        metadata={
                            "dialect": MARKDOWN_DIALECT,
                            "unit_type": "sheet",
                            "unit_label": title,
                            "char_count": len(text),
                            "has_tables": has_tables,
                            "low_text_signal": False,
                        },
                    )
                )

            return ExtractionResult(metadata={}, pages=tuple(pages))
        except PermanentProcessingError:
            raise
        except (
            InvalidFileException,
            OSError,
            ValueError,
            RuntimeError,
            KeyError,
        ) as exc:
            raise PermanentProcessingError(f"invalid XLSX: {exc}") from exc
        finally:
            if workbook is not None:
                workbook.close()
