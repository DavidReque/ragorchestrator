from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class PageInput:
    page_number: int
    text_content: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ChunkResult:
    chunk_index: int
    text_content: str
    page_start: int
    page_end: int
    char_start: int
    char_end: int
    content_hash: str
    chunker_version: str

# This function normalizes the text content of the pages by removing extra whitespace and line breaks, and returns a single string of text along with a tuple of ranges indicating the start and end character positions of each page in the normalized text.
def normalize_pages(pages) -> tuple[str, tuple[tuple[int, int, int], ...]]:
    parts: list[tuple[str, int]] = []
    for page in pages:
        text = page.text_content.replace("\r\n", "\n").replace("\r", "\n")
        text = "\n".join(line.rstrip(" \t") for line in text.split("\n"))
        text = text.strip()
        if not text:
            continue
        parts.append((text, page.page_number))
    pieces: list[str] = []
    ranges: list[tuple[int, int, int]] = []
    pos = 0
    for i, (text, page_number) in enumerate(parts):
        if i:
            pieces.append("\n\n")
            pos += 2
        ranges.append((pos, pos + len(text), page_number))
        pieces.append(text)
        pos += len(text)
    return "".join(pieces), tuple(ranges) # Return the normalized text and the ranges of each page in the text


# This function takes a list of PageInput objects and chunks the text content into smaller pieces based on the specified size and overlap parameters. It returns a tuple of ChunkResult objects, each containing information about the chunked text, including its index, content, page range, character range, content hash, and chunker version.
def chunk_pages(
    pages,
    size_chars: int,
    overlap_chars: int,
    chunker_version: str,
) -> tuple[ChunkResult, ...]:
    if size_chars <= 0:
        raise ValueError("size_chars must be positive")
    if overlap_chars < 0:
        raise ValueError("overlap_chars must be non-negative")
    if overlap_chars >= size_chars:
        raise ValueError("overlap_chars must be less than size_chars")
    if chunker_version == "structure-v1":
        from .structured import chunk_pages_structured

        return chunk_pages_structured(pages, size_chars, overlap_chars, chunker_version)
    return _chunk_pages_chars(pages, size_chars, overlap_chars, chunker_version)


def _chunk_pages_chars(
    pages,
    size_chars: int,
    overlap_chars: int,
    chunker_version: str,
) -> tuple[ChunkResult, ...]:
    text, ranges = normalize_pages(pages)
    if not text.strip():
        return ()
    results: list[ChunkResult] = []
    cursor = 0
    chunk_index = 0
    length = len(text)
    while cursor < length:
        window_end = min(cursor + size_chars, length)
        cut = _choose_cut(text, ranges, cursor, window_end)
        piece = text[cursor:cut]
        page_start, page_end = _page_bounds(ranges, cursor, cut)
        results.append(
            ChunkResult(
                chunk_index=chunk_index,
                text_content=piece,
                page_start=page_start,
                page_end=page_end,
                char_start=cursor,
                char_end=cut,
                content_hash=hashlib.sha256(piece.encode("utf-8")).hexdigest(),
                chunker_version=chunker_version,
            )
        )
        chunk_index += 1
        next_cursor = cut - overlap_chars
        if next_cursor <= cursor:
            next_cursor = cut
        cursor = next_cursor
    return tuple(results)

# This function chooses the best cut point for chunking the text based on the specified ranges, cursor position, and window end. It prioritizes cutting at page boundaries, then at paragraph separators, then at line breaks, and finally at spaces. If no suitable cut point is found, it defaults to the window end.
def _choose_cut(
    text: str,
    ranges: tuple[tuple[int, int, int], ...],
    cursor: int,
    window_end: int,
) -> int:
    length = len(text)
    best: int | None = None
    for _start, end, _page_number in ranges:
        if cursor < end <= window_end and (best is None or end > best):
            best = end
    if best is not None:
        return best
    for i in range(window_end, cursor, -1):
        if i + 1 < length and text[i] == "\n" and text[i + 1] == "\n":
            return i
    for i in range(window_end, cursor, -1):
        if text[i] == "\n" and not _in_paragraph_separator(text, i):
            return i
    for i in range(window_end, cursor, -1):
        if text[i] == " ":
            return i
    return window_end


def _in_paragraph_separator(text: str, i: int) -> bool:
    if i + 1 < len(text) and text[i + 1] == "\n":
        return True
    if i > 0 and text[i - 1] == "\n":
        return True
    return False


# This function returns the lowest and highest page numbers that overlap with the given character range (start, end). If no pages overlap, it returns the closest page number to the range.
def _page_bounds(
    ranges: tuple[tuple[int, int, int], ...],
    start: int,
    end: int,
) -> tuple[int, int]:
    lo: int | None = None
    hi: int | None = None
    for range_start, range_end, page_number in ranges:
        if range_start < end and range_end > start:
            lo = page_number if lo is None or page_number < lo else lo
            hi = page_number if hi is None or page_number > hi else hi
    if lo is not None:
        return lo, hi
    if not ranges:
        return 0, 0
    best_page = ranges[0][2]
    best_dist: int | None = None
    for range_start, range_end, page_number in ranges:
        if range_end <= start:
            dist = start - range_end
        elif range_start >= end:
            dist = range_start - end
        else:
            dist = 0
        if best_dist is None or dist < best_dist:
            best_dist = dist
            best_page = page_number
    return best_page, best_page
