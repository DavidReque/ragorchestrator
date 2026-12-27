from __future__ import annotations

import hashlib
import re
from collections.abc import Sequence
from dataclasses import dataclass

from .chunker import ChunkResult, PageInput, _page_bounds, normalize_pages

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_GFM_SEPARATOR_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
_ISOLATED_UNIT_TYPES = frozenset({"sheet", "slide"})
_MIN_CONTEXT_SIZE_CHARS = 64
_MAX_CONTEXT_PREFIX_CHARS = 200
_CONTEXT_OPEN = "[Context: "
_CONTEXT_CLOSE = "]\n\n"


@dataclass(frozen=True)
class _HeadingBlock:
    level: int
    title: str
    text: str
    src_start: int
    src_end: int


@dataclass(frozen=True)
class _TableBlock:
    header_text: str
    rows: tuple[tuple[str, int, int], ...]
    text: str
    src_start: int
    src_end: int


@dataclass(frozen=True)
class _ParagraphBlock:
    text: str
    src_start: int
    src_end: int


_Block = _HeadingBlock | _TableBlock | _ParagraphBlock


def _is_table_start(lines: Sequence[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    first = lines[index].rstrip("\n")
    second = lines[index + 1].rstrip("\n").strip()
    return "|" in first and bool(_GFM_SEPARATOR_RE.match(second))


def _parse_blocks(segment_text: str, base_offset: int) -> list[_Block]:
    lines = segment_text.splitlines(keepends=True)
    offsets: list[int] = []
    pos = 0
    for line in lines:
        offsets.append(pos)
        pos += len(line)

    blocks: list[_Block] = []
    i = 0
    count = len(lines)
    while i < count:
        raw_line = lines[i].rstrip("\n")
        if not raw_line.strip():
            i += 1
            continue

        line_start = base_offset + offsets[i]
        heading_match = _HEADING_RE.match(raw_line)
        if heading_match:
            blocks.append(
                _HeadingBlock(
                    level=len(heading_match.group(1)),
                    title=heading_match.group(2).strip(),
                    text=raw_line,
                    src_start=line_start,
                    src_end=line_start + len(raw_line),
                )
            )
            i += 1
            continue

        if _is_table_start(lines, i):
            header_end_rel = offsets[i + 1] + len(lines[i + 1].rstrip("\n"))
            header_text = segment_text[offsets[i]:header_end_rel]
            rows: list[tuple[str, int, int]] = []
            j = i + 2
            while j < count:
                row_text = lines[j].rstrip("\n")
                if not row_text.strip() or "|" not in row_text:
                    break
                row_start = base_offset + offsets[j]
                rows.append((row_text, row_start, row_start + len(row_text)))
                j += 1
            table_end = rows[-1][2] if rows else base_offset + header_end_rel
            blocks.append(
                _TableBlock(
                    header_text=header_text,
                    rows=tuple(rows),
                    text=segment_text[offsets[i]:table_end - base_offset],
                    src_start=line_start,
                    src_end=table_end,
                )
            )
            i = j
            continue

        j = i + 1
        while j < count:
            candidate = lines[j].rstrip("\n")
            if (
                not candidate.strip()
                or _HEADING_RE.match(candidate)
                or _is_table_start(lines, j)
            ):
                break
            j += 1
        para_end_rel = offsets[j - 1] + len(lines[j - 1].rstrip("\n"))
        blocks.append(
            _ParagraphBlock(
                text=segment_text[offsets[i]:para_end_rel],
                src_start=line_start,
                src_end=base_offset + para_end_rel,
            )
        )
        i = j

    return blocks


def _format_context_prefix(labels: Sequence[str], size_chars: int) -> str:
    if size_chars < _MIN_CONTEXT_SIZE_CHARS or not labels:
        return ""
    max_prefix = min(_MAX_CONTEXT_PREFIX_CHARS, max(0, size_chars // 4))
    overhead = len(_CONTEXT_OPEN) + len(_CONTEXT_CLOSE)
    if max_prefix <= overhead:
        return ""

    for start in range(len(labels)):
        candidate = f"{_CONTEXT_OPEN}{' > '.join(labels[start:])}{_CONTEXT_CLOSE}"
        if len(candidate) <= max_prefix:
            return candidate

    avail = max_prefix - overhead
    if avail < 4:
        return ""
    return f"{_CONTEXT_OPEN}{labels[-1][:avail - 3]}...{_CONTEXT_CLOSE}"


def _active_labels(
    stack: Sequence[tuple[int, str]],
    unit_type: str | None,
    unit_label: str,
    *,
    is_heading_start: bool = False,
) -> list[str]:
    base = [title for _, title in stack[:-1]] if is_heading_start and stack else [title for _, title in stack]
    if unit_type == "sheet" and unit_label:
        if not base or base[0] != unit_label:
            if not (is_heading_start and stack and stack[-1][1] == unit_label):
                return [unit_label, *base]
    return base


def _choose_narrative_cut(text: str, cursor: int, window_end: int) -> int:
    if window_end >= len(text):
        return len(text)
    for i in range(window_end, cursor, -1):
        if text[i] == "\n":
            return i
    for i in range(window_end, cursor, -1):
        if text[i] == " ":
            return i
    return window_end


def _clean_overlap_tail(text: str, max_len: int) -> str:
    if max_len <= 0 or not text:
        return ""
    if len(text) <= max_len:
        return text.strip()
    start = len(text) - max_len
    if start > 0 and not text[start - 1].isspace():
        idx = start
        while idx < len(text) and not text[idx].isspace():
            idx += 1
        while idx < len(text) and text[idx].isspace():
            idx += 1
        if idx >= len(text):
            return ""
        start = idx
    return text[start:].strip()


def _split_paragraph(
    text: str,
    base_start: int,
    first_budget: int,
    cont_budget: int,
    overlap_chars: int,
) -> list[tuple[str, int, int]]:
    pieces: list[tuple[str, int, int]] = []
    length = len(text)
    cursor = 0
    while cursor < length:
        while cursor < length and text[cursor].isspace():
            cursor += 1
        if cursor >= length:
            break
        budget = max(1, first_budget if not pieces else cont_budget)
        window_end = min(cursor + budget, length)
        cut = _choose_narrative_cut(text, cursor, window_end)
        end = cut
        while end > cursor and text[end - 1].isspace():
            end -= 1
        if end > cursor:
            pieces.append((text[cursor:end], base_start + cursor, base_start + end))
        if cut >= length:
            break

        overlap_cap = min(overlap_chars, max(0, cut - cursor - 1))
        if overlap_cap > 0:
            raw_start = cut - overlap_cap
            next_cursor = raw_start
            if raw_start > 0 and not text[raw_start - 1].isspace():
                idx = raw_start
                while idx < cut and not text[idx].isspace():
                    idx += 1
                while idx < cut and text[idx].isspace():
                    idx += 1
                next_cursor = idx if cursor < idx < cut else cut
            if next_cursor <= cursor:
                next_cursor = cut
        else:
            next_cursor = cut
        cursor = next_cursor
    return pieces


def _segment_ranges(
    ranges: tuple[tuple[int, int, int], ...],
    page_meta: dict[int, dict],
) -> list[tuple[int, int, str | None, str]]:
    segments: list[tuple[int, int, str | None, str]] = []
    cont_start: int | None = None
    cont_end: int | None = None

    for r_start, r_end, page_number in ranges:
        meta = page_meta.get(page_number, {})
        unit_type = meta.get("unit_type")
        if unit_type in _ISOLATED_UNIT_TYPES:
            if cont_start is not None and cont_end is not None:
                segments.append((cont_start, cont_end, None, ""))
                cont_start = None
                cont_end = None
            raw_label = meta.get("unit_label")
            unit_label = raw_label.strip() if isinstance(raw_label, str) else ""
            segments.append((r_start, r_end, unit_type, unit_label))
        else:
            if cont_start is None:
                cont_start = r_start
            cont_end = r_end

    if cont_start is not None and cont_end is not None:
        segments.append((cont_start, cont_end, None, ""))
    return segments


def chunk_pages_structured(
    pages: Sequence[PageInput],
    size_chars: int,
    overlap_chars: int,
    chunker_version: str,
) -> tuple[ChunkResult, ...]:
    text, ranges = normalize_pages(pages)
    if not text.strip():
        return ()

    page_meta = {page.page_number: page.metadata or {} for page in pages}
    results: list[ChunkResult] = []

    def _emit(piece: str, src_start: int, src_end: int) -> None:
        page_start, page_end = _page_bounds(ranges, src_start, src_end)
        results.append(
            ChunkResult(
                chunk_index=len(results),
                text_content=piece,
                page_start=page_start,
                page_end=page_end,
                char_start=src_start,
                char_end=src_end,
                content_hash=hashlib.sha256(piece.encode("utf-8")).hexdigest(),
                chunker_version=chunker_version,
            )
        )

    for seg_start, seg_end, unit_type, unit_label in _segment_ranges(ranges, page_meta):
        blocks = _parse_blocks(text[seg_start:seg_end], seg_start)
        stack: list[tuple[int, str]] = []
        buf_parts: list[str] = []
        buf_prefix_labels: list[str] = []
        buf_src_start = 0
        buf_src_end = 0
        buf_only_headings = True
        buf_ends_with_table = False
        last_narrative_body = ""
        last_narrative_end = 0

        def _buf_text() -> str:
            return "\n\n".join(buf_parts)

        def _flush_buffer() -> None:
            nonlocal buf_parts, buf_prefix_labels, buf_src_start, buf_src_end
            nonlocal buf_only_headings, buf_ends_with_table
            nonlocal last_narrative_body, last_narrative_end
            if not buf_parts:
                return
            body = _buf_text()
            prefix = _format_context_prefix(buf_prefix_labels, size_chars)
            _emit(f"{prefix}{body}", buf_src_start, buf_src_end)
            if buf_ends_with_table:
                last_narrative_body = ""
                last_narrative_end = 0
            else:
                last_narrative_body = body
                last_narrative_end = buf_src_end
            buf_parts = []
            buf_prefix_labels = []
            buf_src_start = 0
            buf_src_end = 0
            buf_only_headings = True
            buf_ends_with_table = False

        def _open_buffer(
            part: str,
            src_start: int,
            src_end: int,
            prefix_labels: list[str],
            *,
            is_heading: bool = False,
            is_table: bool = False,
        ) -> None:
            nonlocal buf_parts, buf_prefix_labels, buf_src_start, buf_src_end
            nonlocal buf_only_headings, buf_ends_with_table
            buf_parts = [part]
            buf_prefix_labels = prefix_labels
            buf_src_start = src_start
            buf_src_end = src_end
            buf_only_headings = is_heading
            buf_ends_with_table = is_table

        def _append_buffer(
            part: str,
            src_end: int,
            *,
            is_heading: bool = False,
            is_table: bool = False,
        ) -> None:
            nonlocal buf_src_end, buf_only_headings, buf_ends_with_table
            buf_parts.append(part)
            buf_src_end = src_end
            buf_only_headings = buf_only_headings and is_heading
            buf_ends_with_table = is_table

        def _emit_tail_pieces(
            pieces: Sequence[tuple[str, int, int]],
            cont_prefix: str,
            cont_labels: list[str],
        ) -> None:
            nonlocal last_narrative_body, last_narrative_end
            if not pieces:
                return
            for piece_text, piece_start, piece_end in pieces[:-1]:
                _emit(f"{cont_prefix}{piece_text}", piece_start, piece_end)
                last_narrative_body = piece_text
                last_narrative_end = piece_end
            last_text, last_start, last_end = pieces[-1]
            _open_buffer(last_text, last_start, last_end, cont_labels)

        for index, block in enumerate(blocks):
            if isinstance(block, _HeadingBlock):
                next_block = blocks[index + 1] if index + 1 < len(blocks) else None
                if buf_parts:
                    cur_prefix = _format_context_prefix(buf_prefix_labels, size_chars)
                    added_len = len(cur_prefix) + len(_buf_text()) + 2 + len(block.text)
                    lookahead_len = added_len + (
                        2 + len(next_block.text) if next_block is not None else 0
                    )
                    if (not buf_only_headings and lookahead_len > size_chars) or added_len > size_chars:
                        _flush_buffer()

                while stack and stack[-1][0] >= block.level:
                    stack.pop()
                stack.append((block.level, block.title))

                if buf_parts:
                    _append_buffer(block.text, block.src_end, is_heading=True)
                else:
                    labels = _active_labels(
                        stack, unit_type, unit_label, is_heading_start=True
                    )
                    _open_buffer(
                        block.text, block.src_start, block.src_end, labels, is_heading=True
                    )
                continue

            if isinstance(block, _TableBlock):
                if buf_parts:
                    cur_prefix = _format_context_prefix(buf_prefix_labels, size_chars)
                    if len(cur_prefix) + len(_buf_text()) + 2 + len(block.text) <= size_chars:
                        _append_buffer(block.text, block.src_end, is_table=True)
                        continue
                    _flush_buffer()

                table_labels = _active_labels(stack, unit_type, unit_label)
                table_prefix = _format_context_prefix(table_labels, size_chars)
                if len(table_prefix) + len(block.text) <= size_chars:
                    _emit(f"{table_prefix}{block.text}", block.src_start, block.src_end)
                    last_narrative_body = ""
                    last_narrative_end = 0
                    continue

                base_header = f"{table_prefix}{block.header_text}"
                if not block.rows:
                    _emit(base_header, block.src_start, block.src_end)
                    last_narrative_body = ""
                    last_narrative_end = 0
                    continue

                chunk_rows: list[tuple[str, int, int]] = []
                cur_len = len(base_header)
                is_first_subchunk = True
                for row_text, row_start, row_end in block.rows:
                    candidate_len = cur_len + 1 + len(row_text)
                    if chunk_rows and candidate_len > size_chars:
                        sub_start = block.src_start if is_first_subchunk else chunk_rows[0][1]
                        sub_text = "\n".join([base_header, *(r[0] for r in chunk_rows)])
                        _emit(sub_text, sub_start, chunk_rows[-1][2])
                        is_first_subchunk = False
                        chunk_rows = [(row_text, row_start, row_end)]
                        cur_len = len(base_header) + 1 + len(row_text)
                    else:
                        chunk_rows.append((row_text, row_start, row_end))
                        cur_len = candidate_len

                if chunk_rows:
                    sub_start = block.src_start if is_first_subchunk else chunk_rows[0][1]
                    sub_text = "\n".join([base_header, *(r[0] for r in chunk_rows)])
                    _emit(sub_text, sub_start, chunk_rows[-1][2])
                last_narrative_body = ""
                last_narrative_end = 0
                continue

            # Paragraph block.
            cont_labels = _active_labels(stack, unit_type, unit_label)
            cont_prefix = _format_context_prefix(cont_labels, size_chars)
            cont_budget = max(1, size_chars - len(cont_prefix))

            if buf_parts:
                cur_prefix = _format_context_prefix(buf_prefix_labels, size_chars)
                if len(cur_prefix) + len(_buf_text()) + 2 + len(block.text) <= size_chars:
                    _append_buffer(block.text, block.src_end)
                    continue
                if buf_only_headings:
                    remaining = size_chars - len(cur_prefix) - len(_buf_text()) - 2
                    if remaining >= 1:
                        pieces = _split_paragraph(
                            block.text,
                            block.src_start,
                            remaining,
                            cont_budget,
                            overlap_chars,
                        )
                        first_text, _first_start, first_end = pieces[0]
                        _append_buffer(first_text, first_end)
                        _flush_buffer()
                        _emit_tail_pieces(pieces[1:], cont_prefix, cont_labels)
                        continue
                _flush_buffer()

            tail = (
                _clean_overlap_tail(
                    last_narrative_body, min(overlap_chars, max(0, cont_budget // 2))
                )
                if last_narrative_body and overlap_chars > 0
                else ""
            )
            if tail and len(tail) + 2 + len(block.text) <= cont_budget:
                _open_buffer(
                    f"{tail}\n\n{block.text}",
                    max(0, last_narrative_end - len(tail)),
                    block.src_end,
                    cont_labels,
                )
                continue

            if tail and cont_budget - len(tail) - 2 >= 1:
                first_budget = cont_budget - len(tail) - 2
                pieces = _split_paragraph(
                    block.text, block.src_start, first_budget, cont_budget, overlap_chars
                )
                first_text, _first_start, first_end = pieces[0]
                first_body = f"{tail}\n\n{first_text}"
                first_src_start = max(0, last_narrative_end - len(tail))
                if len(pieces) == 1:
                    _open_buffer(first_body, first_src_start, first_end, cont_labels)
                else:
                    _emit(f"{cont_prefix}{first_body}", first_src_start, first_end)
                    last_narrative_body = first_body
                    last_narrative_end = first_end
                    _emit_tail_pieces(pieces[1:], cont_prefix, cont_labels)
                continue

            if len(block.text) <= cont_budget:
                _open_buffer(block.text, block.src_start, block.src_end, cont_labels)
                continue

            pieces = _split_paragraph(
                block.text, block.src_start, cont_budget, cont_budget, overlap_chars
            )
            _emit_tail_pieces(pieces, cont_prefix, cont_labels)

        _flush_buffer()

    return tuple(results)
