from pathlib import Path

from bs4 import BeautifulSoup, Comment, Doctype, NavigableString, Tag

from app.parsers.base import (
    MARKDOWN_DIALECT,
    MAX_EXTRACTED_CHARS,
    ExtractionResult,
    PageResult,
    enforce_char_budget,
    normalize_newlines,
    read_utf8_text,
    render_markdown_table,
)

_STRIPPED_TAGS = ("script", "style", "noscript", "template")
_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}


def _collapse_ws(text: str) -> str:
    return " ".join(text.split())


def _extract_table(table: Tag) -> str:
    rows = []
    for tr in table.find_all("tr"):
        if tr.find_parent("table") is not table:
            continue
        cells = [
            _collapse_ws(cell.get_text(" ", strip=True))
            for cell in tr.find_all(["th", "td"], recursive=False)
        ]
        if cells:
            rows.append(cells)
    return render_markdown_table(rows)


def _walk_blocks(node: Tag, blocks: list[str]) -> bool:
    has_tables = False
    for child in node.children:
        if isinstance(child, (Comment, Doctype)):
            continue
        if isinstance(child, NavigableString):
            text = _collapse_ws(str(child))
            if text:
                blocks.append(text)
            continue
        if not isinstance(child, Tag):
            continue

        tag = child.name.lower()
        if tag in _HEADING_TAGS:
            heading = _collapse_ws(child.get_text(" ", strip=True))
            if heading:
                blocks.append(f"{'#' * _HEADING_TAGS[tag]} {heading}")
        elif tag == "table":
            rendered = _extract_table(child)
            if rendered:
                has_tables = True
                blocks.append(rendered)
        elif tag in ("ul", "ol"):
            items = []
            for idx, li in enumerate(child.find_all("li", recursive=False), start=1):
                item_text = _collapse_ws(li.get_text(" ", strip=True))
                if item_text:
                    prefix = "-" if tag == "ul" else f"{idx}."
                    items.append(f"{prefix} {item_text}")
            if items:
                blocks.append("\n".join(items))
        elif tag in ("p", "blockquote"):
            para = _collapse_ws(child.get_text(" ", strip=True))
            if para:
                blocks.append(para)
        elif tag == "pre":
            pre = normalize_newlines(child.get_text()).strip("\n")
            if pre:
                blocks.append(pre)
        else:
            if _walk_blocks(child, blocks):
                has_tables = True
    return has_tables


class HtmlParser:
    def __init__(self, max_chars: int | None = None) -> None:
        self._max_chars = max_chars

    def parse(self, path: Path) -> ExtractionResult:
        raw_html = read_utf8_text(path, label="HTML file")
        soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup.find_all(_STRIPPED_TAGS):
            tag.decompose()
        for comment in soup.find_all(string=lambda s: isinstance(s, Comment)):
            comment.extract()

        root = soup.body if soup.body is not None else soup
        blocks: list[str] = []
        has_tables = _walk_blocks(root, blocks)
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
