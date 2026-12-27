from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import time

import fitz

from app.parsers.base import (
    LOW_TEXT_CHAR_THRESHOLD,
    MARKDOWN_DIALECT,
    MAX_EXTRACTED_CHARS,
    ExtractionResult,
    PageResult,
    PermanentProcessingError,
    enforce_char_budget,
    normalize_newlines,
    render_markdown_table,
)
from app.parsers.ocr import NoopOCRProvider, OCRProvider
from app.parsers.pdf_layout import (
    MARGIN_BAND_RATIO,
    MIN_GUTTER_RATIO,
    BBox,
    LayoutItem,
    TextLine,
    classify_heading_level,
    compute_body_font_size,
    detect_repeated_margin_signatures,
    is_line_in_tables,
    normalize_margin_signature,
    order_page_items,
)

_BOLD_FONT_FLAG = 16


@dataclass(frozen=True)
class _PageDraft:
    width: float
    height: float
    rotation: int
    has_images: bool
    table_items: tuple[LayoutItem, ...]
    blocks: tuple[tuple[tuple[int, TextLine], ...], ...]


@dataclass(frozen=True)
class _PreparedPage:
    page_index: int
    draft: _PageDraft
    text: str
    multi_column: bool
    low_text_signal: bool


def _render_page_png(page: fitz.Page, target_dpi: int, max_pixels: int) -> bytes:
    width = max(float(page.rect.width), 1.0)
    height = max(float(page.rect.height), 1.0)
    scale = max(float(target_dpi), 1.0) / 72.0
    if (width * scale) * (height * scale) > max_pixels:
        scale = math.sqrt(max_pixels / (width * height))
    while math.ceil(width * scale) * math.ceil(height * scale) > max_pixels:
        scale *= 0.99
    pixmap = page.get_pixmap(
        matrix=fitz.Matrix(scale, scale),
        colorspace=fitz.csGRAY,
    )
    return pixmap.tobytes("png")


def _extract_page_tables(page: fitz.Page) -> tuple[list[LayoutItem], list[BBox]]:
    try:
        finder = page.find_tables()
        extracted_tables = [
            (table.bbox, table.extract()) for table in getattr(finder, "tables", ())
        ]
    except Exception:
        # Degrade gracefully on pages where vector graphics break table detection.
        return ([], [])

    items: list[LayoutItem] = []
    bboxes: list[BBox] = []
    for table_bbox, raw_rows in extracted_tables:
        if not raw_rows:
            continue
        rows = [
            ["" if cell is None else str(cell).strip() for cell in row]
            for row in raw_rows
        ]
        rows = [row for row in rows if any(row)]
        if len(rows) < 2:
            continue
        width = max(len(row) for row in rows)
        padded = [row + [""] * (width - len(row)) for row in rows]
        keep_cols = [col for col in range(width) if any(row[col] for row in padded)]
        if len(keep_cols) < 2:
            continue
        trimmed = [[row[col] for col in keep_cols] for row in padded]
        bbox = tuple(float(coord) for coord in table_bbox)
        items.append(
            LayoutItem(kind="table", bbox=bbox, text=render_markdown_table(trimmed))
        )
        bboxes.append(bbox)
    return (items, bboxes)


def _dominant_style(entries: Sequence[tuple[int, float, bool]]) -> tuple[float, bool]:
    size_weights: Counter[float] = Counter()
    bold_weight = 0
    total_weight = 0
    for weight, font_size, is_bold in entries:
        if weight == 0:
            continue
        size_weights[font_size] += weight
        total_weight += weight
        if is_bold:
            bold_weight += weight
    font_size = size_weights.most_common(1)[0][0] if size_weights else 0.0
    return (font_size, bold_weight * 2 > total_weight)


def _extract_text_line(line: dict) -> TextLine | None:
    spans = line.get("spans", ())
    text = "".join(span.get("text", "") for span in spans).strip()
    if not text:
        return None

    font_size, is_bold = _dominant_style(
        [
            (
                sum(1 for ch in span.get("text", "") if not ch.isspace()),
                float(span.get("size", 0.0)),
                bool(int(span.get("flags", 0)) & _BOLD_FONT_FLAG),
            )
            for span in spans
        ]
    )
    bbox = tuple(float(coord) for coord in line["bbox"])
    return TextLine(bbox=bbox, text=text, font_size=font_size, is_bold=is_bold)


def _flush_text_group(group: Sequence[TextLine], body_font_size: float) -> LayoutItem:
    bbox: BBox = (
        min(line.bbox[0] for line in group),
        min(line.bbox[1] for line in group),
        max(line.bbox[2] for line in group),
        max(line.bbox[3] for line in group),
    )
    font_size, is_bold = _dominant_style(
        [
            (
                sum(1 for ch in line.text if not ch.isspace()),
                line.font_size,
                line.is_bold,
            )
            for line in group
        ]
    )
    heading_text = " ".join(line.text for line in group)
    level = classify_heading_level(
        heading_text, font_size, is_bold, len(group), body_font_size
    )
    if level is not None:
        return LayoutItem(kind="heading", bbox=bbox, text=f"{'#' * level} {heading_text}")
    return LayoutItem(
        kind="text", bbox=bbox, text="\n".join(line.text for line in group)
    )


def _build_text_items(
    blocks: Sequence[Sequence[tuple[int, TextLine]]],
    page_width: float,
    page_height: float,
    body_font_size: float,
    top_sigs: frozenset[str],
    bottom_sigs: frozenset[str],
) -> list[LayoutItem]:
    top_limit = MARGIN_BAND_RATIO * page_height
    bottom_limit = (1.0 - MARGIN_BAND_RATIO) * page_height
    min_gutter = MIN_GUTTER_RATIO * page_width
    items: list[LayoutItem] = []

    for block in blocks:
        group: list[TextLine] = []
        prev_idx = -2
        prev_level: int | None = None
        for line_idx, line in block:
            sig = normalize_margin_signature(line.text)
            if (line.bbox[3] <= top_limit and sig in top_sigs) or (
                line.bbox[1] >= bottom_limit and sig in bottom_sigs
            ):
                continue
            line_level = classify_heading_level(
                line.text, line.font_size, line.is_bold, 1, body_font_size
            )
            # Split lines separated by a column-width gutter even if PyMuPDF merged them in one block.
            x_gap = (
                max(line.bbox[0] - group[-1].bbox[2], group[-1].bbox[0] - line.bbox[2])
                if group
                else 0.0
            )
            if group and (
                line_idx != prev_idx + 1
                or line_level != prev_level
                or x_gap >= min_gutter
            ):
                items.append(_flush_text_group(group, body_font_size))
                group = []
            group.append(line)
            prev_idx = line_idx
            prev_level = line_level
        if group:
            items.append(_flush_text_group(group, body_font_size))

    return items


class PdfParser:
    OCR_MAX_IMAGE_PIXELS = 16_000_000

    def __init__(
        self,
        ocr_provider: OCRProvider | None = None,
        *,
        clock: Callable[[], float] = time.monotonic,
        max_chars: int | None = None,
    ) -> None:
        self._ocr_provider = ocr_provider if ocr_provider is not None else NoopOCRProvider()
        self._clock = clock
        self._max_chars = max_chars

    def parse(self, path: Path) -> ExtractionResult:
        document = None
        try:
            if not Path(path).is_file():
                raise PermanentProcessingError(
                    "could not read PDF: path is not a file"
                )
            document = fitz.open(path)
            if len(document) == 0:
                raise PermanentProcessingError("invalid PDF: document has no pages")
            metadata = {
                key: value
                for key, value in (document.metadata or {}).items()
                if isinstance(value, str)
            }
            limit = MAX_EXTRACTED_CHARS if self._max_chars is None else self._max_chars

            drafts: list[_PageDraft] = []
            for page in document:
                table_items, table_bboxes = _extract_page_tables(page)
                blocks: list[tuple[tuple[int, TextLine], ...]] = []
                for block in page.get_text("dict").get("blocks", ()):
                    if block.get("type") != 0:
                        continue
                    surviving: list[tuple[int, TextLine]] = []
                    for line_idx, raw_line in enumerate(block.get("lines", ())):
                        text_line = _extract_text_line(raw_line)
                        if text_line is None or is_line_in_tables(
                            text_line.bbox, table_bboxes
                        ):
                            continue
                        surviving.append((line_idx, text_line))
                    if surviving:
                        blocks.append(tuple(surviving))
                drafts.append(
                    _PageDraft(
                        width=float(page.rect.width),
                        height=float(page.rect.height),
                        rotation=int(page.rotation),
                        has_images=bool(page.get_images()),
                        table_items=tuple(table_items),
                        blocks=tuple(blocks),
                    )
                )

            pages_lines = [
                [line for block in draft.blocks for _, line in block]
                for draft in drafts
            ]
            page_heights = [draft.height for draft in drafts]
            body_font_size = compute_body_font_size(pages_lines)
            top_sigs, bottom_sigs = detect_repeated_margin_signatures(
                pages_lines, page_heights
            )

            prepared: list[_PreparedPage] = []
            for page_index, draft in enumerate(drafts, start=1):
                items = _build_text_items(
                    draft.blocks,
                    draft.width,
                    draft.height,
                    body_font_size,
                    top_sigs,
                    bottom_sigs,
                )
                items.extend(draft.table_items)
                ordered_items, multi_column = order_page_items(items, draft.width)
                text = "\n\n".join(item.text for item in ordered_items)
                low_text_signal = (
                    len(text.strip()) < LOW_TEXT_CHAR_THRESHOLD and draft.has_images
                )
                prepared.append(
                    _PreparedPage(
                        page_index=page_index,
                        draft=draft,
                        text=text,
                        multi_column=multi_column,
                        low_text_signal=low_text_signal,
                    )
                )

            if self._ocr_provider.enabled:
                ocr_candidates = sum(1 for item in prepared if item.low_text_signal)
                if ocr_candidates > self._ocr_provider.max_pages_per_doc:
                    raise PermanentProcessingError(
                        f"OCR page limit exceeded ({ocr_candidates} > {self._ocr_provider.max_pages_per_doc})"
                    )
                deadline = self._clock() + self._ocr_provider.doc_timeout_seconds
            else:
                deadline = 0.0

            total_chars = 0
            pages = []
            for item in prepared:
                final_text = item.text
                ocr_applied = False
                if self._ocr_provider.enabled and item.low_text_signal:
                    remaining = deadline - self._clock()
                    if remaining <= 0:
                        raise PermanentProcessingError(
                            f"OCR document timeout exceeded ({self._ocr_provider.doc_timeout_seconds}s)"
                        )
                    png_bytes = _render_page_png(
                        document[item.page_index - 1],
                        self._ocr_provider.dpi,
                        self.OCR_MAX_IMAGE_PIXELS,
                    )
                    page_timeout = min(
                        float(self._ocr_provider.page_timeout_seconds), remaining
                    )
                    ocr_text = normalize_newlines(
                        self._ocr_provider.extract_text(
                            png_bytes, timeout_seconds=page_timeout
                        )
                    ).strip()
                    if len(ocr_text) > len(item.text.strip()):
                        final_text = ocr_text
                    ocr_applied = True

                total_chars += len(final_text)
                enforce_char_budget(total_chars, limit)
                page_metadata: dict[str, object] = {
                    "width": item.draft.width,
                    "height": item.draft.height,
                    "rotation": item.draft.rotation,
                    "char_count": len(final_text),
                    "dialect": MARKDOWN_DIALECT,
                    "unit_type": "page",
                    "has_tables": len(item.draft.table_items) > 0,
                    "low_text_signal": item.low_text_signal,
                    "multi_column": item.multi_column,
                    "ocr_applied": ocr_applied,
                }
                if ocr_applied:
                    page_metadata["ocr_engine"] = self._ocr_provider.engine_name
                pages.append(
                    PageResult(
                        page_number=item.page_index,
                        text_content=final_text,
                        metadata=page_metadata,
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
