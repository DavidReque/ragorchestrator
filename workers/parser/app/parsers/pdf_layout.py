from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
import re
from typing import Literal

BBox = tuple[float, float, float, float]

_DEFAULT_BODY_FONT_SIZE = 11.0
MARGIN_BAND_RATIO = 0.10
_MARGIN_MAX_CHARS = 120
_MARGIN_MIN_PAGES = 3
_FULL_WIDTH_RATIO = 0.55
_CENTER_LEFT_RATIO = 0.42
_CENTER_RIGHT_RATIO = 0.58
MIN_GUTTER_RATIO = 0.03
_SUBSTANTIVE_MIN_ITEMS = 2
_SUBSTANTIVE_MIN_CHARS = 40
_RATIO_EPS = 1e-9
_DIGITS_RE = re.compile(r"\d+")


@dataclass(frozen=True)
class TextLine:
    bbox: BBox
    text: str
    font_size: float
    is_bold: bool


@dataclass(frozen=True)
class LayoutItem:
    kind: Literal["heading", "text", "table"]
    bbox: BBox
    text: str


def is_line_in_tables(
    line_bbox: BBox,
    table_bboxes: Sequence[BBox],
    tolerance: float = 2.0,
) -> bool:
    lx0, ly0, lx1, ly1 = line_bbox
    cx = (lx0 + lx1) / 2.0
    cy = (ly0 + ly1) / 2.0
    line_area = max(0.0, lx1 - lx0) * max(0.0, ly1 - ly0)

    for tx0, ty0, tx1, ty1 in table_bboxes:
        if (
            tx0 - tolerance <= cx <= tx1 + tolerance
            and ty0 - tolerance <= cy <= ty1 + tolerance
        ):
            return True
        if line_area > 0.0:
            inter_w = max(0.0, min(lx1, tx1) - max(lx0, tx0))
            inter_h = max(0.0, min(ly1, ty1) - max(ly0, ty0))
            if inter_w * inter_h >= 0.5 * line_area:
                return True
    return False


def compute_body_font_size(pages_lines: Sequence[Sequence[TextLine]]) -> float:
    counts: Counter[float] = Counter()
    for lines in pages_lines:
        for line in lines:
            weight = len(line.text.strip())
            if weight == 0 or line.font_size <= 0.0:
                continue
            bucket = round(line.font_size * 2.0) / 2.0
            counts[bucket] += weight
    if not counts:
        return _DEFAULT_BODY_FONT_SIZE
    return counts.most_common(1)[0][0]


def normalize_margin_signature(text: str) -> str:
    return _DIGITS_RE.sub("#", text.strip().lower())


def detect_repeated_margin_signatures(
    pages_lines: Sequence[Sequence[TextLine]],
    page_heights: Sequence[float],
) -> tuple[frozenset[str], frozenset[str]]:
    page_count = len(pages_lines)
    if page_count < _MARGIN_MIN_PAGES:
        return (frozenset(), frozenset())

    top_counts: Counter[str] = Counter()
    bottom_counts: Counter[str] = Counter()
    for lines, page_height in zip(pages_lines, page_heights):
        if page_height <= 0.0:
            continue
        top_limit = MARGIN_BAND_RATIO * page_height
        bottom_limit = (1.0 - MARGIN_BAND_RATIO) * page_height
        seen_top: set[str] = set()
        seen_bottom: set[str] = set()
        for line in lines:
            stripped = line.text.strip()
            if not stripped or len(stripped) > _MARGIN_MAX_CHARS:
                continue
            sig = normalize_margin_signature(stripped)
            _, y0, _, y1 = line.bbox
            if y1 <= top_limit:
                seen_top.add(sig)
            if y0 >= bottom_limit:
                seen_bottom.add(sig)
        top_counts.update(seen_top)
        bottom_counts.update(seen_bottom)

    def _frequent(counts: Counter[str]) -> frozenset[str]:
        # count * 5 >= page_count * 3 matches >= 0.60 without float rounding.
        return frozenset(
            sig
            for sig, count in counts.items()
            if count >= _MARGIN_MIN_PAGES and count * 5 >= page_count * 3
        )

    return (_frequent(top_counts), _frequent(bottom_counts))


def classify_heading_level(
    text: str,
    font_size: float,
    is_bold: bool,
    line_count: int,
    body_font_size: float,
) -> int | None:
    cleaned = text.strip()
    if (
        not cleaned
        or line_count > 2
        or len(cleaned) > 160
        or cleaned.startswith("#")
        or cleaned.endswith((".", ",", ";"))
        or body_font_size <= 0.0
    ):
        return None

    ratio = font_size / body_font_size
    if ratio >= 1.45 - _RATIO_EPS:
        return 1
    if ratio >= 1.25 - _RATIO_EPS:
        return 2
    if ratio >= 1.12 - _RATIO_EPS or (
        is_bold and ratio >= 1.05 - _RATIO_EPS and len(cleaned) <= 100
    ):
        return 3
    return None


def _is_full_width_divider(item: LayoutItem, page_width: float) -> bool:
    x0, _, x1, _ = item.bbox
    if (x1 - x0) >= _FULL_WIDTH_RATIO * page_width:
        return True
    # Restrict center-crossing to headings so middle-column prose in 3-col layouts stays intact.
    return (
        item.kind == "heading"
        and x0 < _CENTER_LEFT_RATIO * page_width
        and x1 > _CENTER_RIGHT_RATIO * page_width
    )


def _is_substantive_column(items: Sequence[LayoutItem]) -> bool:
    return (
        len(items) >= _SUBSTANTIVE_MIN_ITEMS
        or sum(len(item.text.strip()) for item in items) >= _SUBSTANTIVE_MIN_CHARS
        or any(item.kind == "table" for item in items)
    )


def _order_band(
    band: Sequence[LayoutItem],
    page_width: float,
) -> tuple[list[LayoutItem], bool]:
    if len(band) < 2:
        return (list(band), False)

    min_gutter = MIN_GUTTER_RATIO * page_width
    columns: list[list[LayoutItem]] = []
    col_end = float("-inf")
    for item in sorted(band, key=lambda it: (it.bbox[0], it.bbox[2])):
        x0, _, x1, _ = item.bbox
        if not columns or x0 - col_end >= min_gutter:
            columns.append([item])
            col_end = x1
        else:
            columns[-1].append(item)
            col_end = max(col_end, x1)

    if len(columns) >= 2 and sum(_is_substantive_column(col) for col in columns) >= 2:
        ordered = [
            item
            for col in columns
            for item in sorted(col, key=lambda it: (it.bbox[1], it.bbox[0]))
        ]
        return (ordered, True)
    return (sorted(band, key=lambda it: (it.bbox[1], it.bbox[0])), False)


def order_page_items(
    items: Sequence[LayoutItem],
    page_width: float,
) -> tuple[tuple[LayoutItem, ...], bool]:
    if not items:
        return ((), False)

    sorted_items = sorted(items, key=lambda it: (it.bbox[1], it.bbox[0]))
    if page_width <= 0.0 or len(sorted_items) < 2:
        return (tuple(sorted_items), False)

    ordered: list[LayoutItem] = []
    band: list[LayoutItem] = []
    multi_column = False

    for item in sorted_items:
        if _is_full_width_divider(item, page_width):
            if band:
                band_items, band_multi = _order_band(band, page_width)
                ordered.extend(band_items)
                multi_column = multi_column or band_multi
                band = []
            ordered.append(item)
        else:
            band.append(item)

    if band:
        band_items, band_multi = _order_band(band, page_width)
        ordered.extend(band_items)
        multi_column = multi_column or band_multi

    return (tuple(ordered), multi_column)
