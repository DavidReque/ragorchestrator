from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import re
from typing import Protocol
from uuid import UUID

from .config import AnswerContextConfig
from .repository import ChunkRecord, SearchResult

_CONTEXT_PREFIX_RE = re.compile(r"^\[Context: ([^\n]+)\]\n\n")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")
_WORD_RE = re.compile(r"\w+")
_GFM_SEPARATOR_RE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
_ISOLATED_UNIT_TYPES = frozenset({"sheet", "slide"})

_MIN_SHINGLE_TOKENS = 12
_SHINGLE_SIZE = 3
_JACCARD_THRESHOLD = 0.85
_CONTAINMENT_THRESHOLD = 0.90
_MIN_CONTAINMENT_SHINGLES = 10
_MIN_OVERLAP_CHARS = 16
_MAX_OVERLAP_CHARS = 800


class ChunkNeighborStore(Protocol):
    def fetch_chunks_by_indices(
        self, tenant_id: UUID, keys: Sequence[tuple[UUID, int]]
    ) -> tuple[ChunkRecord, ...]: ...


@dataclass(frozen=True)
class AssembledSource:
    document_id: UUID
    filename: str
    chunk_index: int
    page_start: int
    page_end: int
    content: str
    score: float
    chunk_indices: tuple[int, ...] = ()


@dataclass
class _ActiveBlock:
    document_id: UUID
    filename: str
    chunks: list[ChunkRecord]
    primary_chunk_index: int
    max_score: float
    min_rank: int
    content: str


def _split_context_prefix(text: str) -> tuple[tuple[str, ...] | None, str]:
    match = _CONTEXT_PREFIX_RE.match(text)
    if not match:
        return None, text
    labels = tuple(part.strip() for part in match.group(1).split(">") if part.strip())
    body = text[match.end():]
    return (labels or None), body


def _shingles(text: str) -> frozenset[str] | frozenset[tuple[str, ...]]:
    tokens = _WORD_RE.findall(text.lower())
    if not tokens:
        return frozenset()
    if len(tokens) < _MIN_SHINGLE_TOKENS:
        return frozenset(tokens)
    return frozenset(
        tuple(tokens[i : i + _SHINGLE_SIZE])
        for i in range(len(tokens) - _SHINGLE_SIZE + 1)
    )


def _deduplicate_results(
    results: tuple[SearchResult, ...],
) -> list[tuple[int, SearchResult]]:
    ranked = sorted(
        enumerate(results),
        key=lambda item: (-item[1].score, item[0]),
    )
    seen_hashes: set[bytes] = set()
    kept_shingles: list[frozenset] = []
    kept: list[tuple[int, SearchResult]] = []

    for orig_rank, result in ranked:
        _, body = _split_context_prefix(result.content)
        normalized = " ".join(body.lower().split())
        digest = hashlib.sha256(normalized.encode("utf-8")).digest()
        if digest in seen_hashes:
            continue

        candidate_shingles = _shingles(body)
        is_duplicate = False
        if candidate_shingles:
            for existing in kept_shingles:
                if not existing:
                    continue
                overlap = len(candidate_shingles & existing)
                if not overlap:
                    continue
                union = len(candidate_shingles) + len(existing) - overlap
                if overlap / union >= _JACCARD_THRESHOLD:
                    is_duplicate = True
                    break
                if (
                    len(candidate_shingles) >= _MIN_CONTAINMENT_SHINGLES
                    and overlap / len(candidate_shingles) >= _CONTAINMENT_THRESHOLD
                ):
                    is_duplicate = True
                    break
        if is_duplicate:
            continue

        seen_hashes.add(digest)
        kept_shingles.append(candidate_shingles)
        kept.append((orig_rank, result))

    return kept


def _truncate_cleanly(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    if max_chars <= 0:
        return ""
    window = text[:max_chars]
    # Keep at least half the budget so an early [Context: ...]\n\n doesn't collapse the chunk.
    floor = max_chars // 2
    for separator in ("\n\n", "\n", " "):
        cut = window.rfind(separator)
        if cut >= floor:
            return window[:cut].rstrip()
    return window.rstrip()


def _starts_with_top_level_heading(body: str) -> bool:
    for line in body.splitlines():
        if line.strip():
            match = _HEADING_RE.match(line)
            return bool(match and len(match.group(1)) == 1)
    return False


def _exit_labels(text: str) -> tuple[str, ...]:
    prefix_labels, body = _split_context_prefix(text)
    stack: list[tuple[int, str]] = (
        [(idx + 1, label) for idx, label in enumerate(prefix_labels)]
        if prefix_labels
        else []
    )
    for line in body.splitlines():
        match = _HEADING_RE.match(line)
        if not match:
            continue
        level = len(match.group(1))
        title = match.group(2).strip()
        while stack and stack[-1][0] >= level:
            stack.pop()
        stack.append((level, title))
    return tuple(title for _, title in stack)


def _labels_match(left: str, right: str) -> bool:
    if left == right:
        return True
    if left.endswith("...") and len(left) > 3:
        return right.startswith(left[:-3])
    if right.endswith("...") and len(right) > 3:
        return left.startswith(right[:-3])
    return False


def _are_adjacent_compatible(left: ChunkRecord, right: ChunkRecord) -> bool:
    if left.document_id != right.document_id or right.chunk_index != left.chunk_index + 1:
        return False
    if left.unit_type in _ISOLATED_UNIT_TYPES or right.unit_type in _ISOLATED_UNIT_TYPES:
        if (left.unit_type, left.page_start, left.page_end) != (
            right.unit_type,
            right.page_start,
            right.page_end,
        ):
            return False

    right_labels, right_body = _split_context_prefix(right.content)
    if right_labels is None and _starts_with_top_level_heading(right_body):
        return False
    left_exit = _exit_labels(left.content)
    if left_exit and right_labels:
        return _labels_match(left_exit[0], right_labels[0])
    return True


def _is_table_header(lines: Sequence[str], index: int) -> bool:
    if index + 1 >= len(lines):
        return False
    return "|" in lines[index] and bool(_GFM_SEPARATOR_RE.match(lines[index + 1].strip()))


def _trailing_table_header(text: str) -> tuple[str, str] | None:
    lines = text.rstrip().splitlines()
    if not lines or "|" not in lines[-1]:
        return None
    i = len(lines) - 1
    while i >= 0 and lines[i].strip() and "|" in lines[i]:
        i -= 1
    start = i + 1
    if _is_table_header(lines, start):
        return (lines[start].strip(), lines[start + 1].strip())
    return None


def _stitch_pair(left_text: str, left_chunk: ChunkRecord, right_chunk: ChunkRecord) -> str:
    right_labels, right_body = _split_context_prefix(right_chunk.content)
    table_header = _trailing_table_header(left_text)
    right_lines = right_body.splitlines()
    if (
        table_header is not None
        and _is_table_header(right_lines, 0)
        and (right_lines[0].strip(), right_lines[1].strip()) == table_header
    ):
        rows = "\n".join(right_lines[2:]).lstrip("\n")
        return f"{left_text.rstrip()}\n{rows}" if rows else left_text

    if right_labels is not None:
        left_exit = _exit_labels(left_text)
        same_isolated = (
            left_chunk.unit_type in _ISOLATED_UNIT_TYPES
            and right_chunk.unit_type == left_chunk.unit_type
            and right_chunk.page_start == left_chunk.page_start
            and right_chunk.page_end == left_chunk.page_end
        )
        candidate = (
            right_body
            if same_isolated or (left_exit and _labels_match(left_exit[0], right_labels[0]))
            else right_chunk.content
        )
    else:
        candidate = right_body

    max_len = min(len(left_text), len(candidate), _MAX_OVERLAP_CHARS)
    for length in range(max_len, _MIN_OVERLAP_CHARS - 1, -1):
        if left_text.endswith(candidate[:length]):
            tail = candidate[length:]
            separator = "\n\n" if tail.startswith("\n") else " "
            remainder = tail.lstrip()
            return f"{left_text.rstrip()}{separator}{remainder}" if remainder else left_text

    return f"{left_text.rstrip()}\n\n{candidate.lstrip()}"


def _stitch_chunks(chunks: Sequence[ChunkRecord]) -> str:
    acc = chunks[0].content
    for index in range(1, len(chunks)):
        acc = _stitch_pair(acc, chunks[index - 1], chunks[index])
    return acc


def _order_sources_for_prompt(blocks: Sequence[_ActiveBlock]) -> tuple[AssembledSource, ...]:
    groups: dict[UUID, list[_ActiveBlock]] = {}
    for block in blocks:
        groups.setdefault(block.document_id, []).append(block)

    ordered_groups = sorted(
        groups.values(),
        key=lambda group: (
            -max(block.max_score for block in group),
            min(block.min_rank for block in group),
        ),
    )

    sources: list[AssembledSource] = []
    for group in ordered_groups:
        for block in sorted(group, key=lambda item: item.chunks[0].chunk_index):
            sources.append(
                AssembledSource(
                    document_id=block.document_id,
                    filename=block.filename,
                    chunk_index=block.primary_chunk_index,
                    page_start=min(chunk.page_start for chunk in block.chunks),
                    page_end=max(chunk.page_end for chunk in block.chunks),
                    content=block.content,
                    score=block.max_score,
                    chunk_indices=tuple(chunk.chunk_index for chunk in block.chunks),
                )
            )
    return tuple(sources)


class ContextAssembler:
    def __init__(
        self,
        config: AnswerContextConfig = AnswerContextConfig(),
        chunk_store: ChunkNeighborStore | None = None,
    ) -> None:
        self._config = config
        self._chunk_store = chunk_store

    def assemble(
        self, tenant_id: UUID, results: tuple[SearchResult, ...]
    ) -> tuple[AssembledSource, ...]:
        if not results:
            return ()

        deduped = _deduplicate_results(results)
        if not deduped:
            return ()

        max_chars = self._config.max_context_chars
        window = self._config.neighbor_window

        # Phase A: reserve seeds by relevance within budget before expanding neighbors.
        reserved: list[tuple[int, SearchResult]] = []
        total_chars = 0
        for orig_rank, result in deduped:
            if not reserved and len(result.content) > max_chars:
                return (
                    AssembledSource(
                        document_id=result.document_id,
                        filename=result.filename,
                        chunk_index=result.chunk_index,
                        page_start=result.page_start,
                        page_end=result.page_end,
                        content=_truncate_cleanly(result.content, max_chars),
                        score=result.score,
                        chunk_indices=(result.chunk_index,),
                    ),
                )
            if total_chars + len(result.content) <= max_chars:
                reserved.append((orig_rank, result))
                total_chars += len(result.content)

        # Phase B: single batched neighbor fetch (when enabled), then fuse & expand.
        fetched: dict[tuple[UUID, int], ChunkRecord] = {}
        if window > 0 and self._chunk_store is not None:
            keys = list(
                dict.fromkeys(
                    (result.document_id, result.chunk_index + offset)
                    for _, result in reserved
                    for offset in range(-window, window + 1)
                    if result.chunk_index + offset >= 0
                )
            )
            if keys:
                for record in self._chunk_store.fetch_chunks_by_indices(tenant_id, keys):
                    fetched[(record.document_id, record.chunk_index)] = record

        active: dict[int, _ActiveBlock] = {}
        claimed: dict[tuple[UUID, int], _ActiveBlock] = {}
        for orig_rank, result in reserved:
            seed_key = (result.document_id, result.chunk_index)
            fetched_seed = fetched.get(seed_key)
            seed_chunk = ChunkRecord(
                document_id=result.document_id,
                chunk_index=result.chunk_index,
                page_start=result.page_start,
                page_end=result.page_end,
                content=result.content,
                unit_type=fetched_seed.unit_type if fetched_seed is not None else None,
            )
            block = _ActiveBlock(
                document_id=result.document_id,
                filename=result.filename,
                chunks=[seed_chunk],
                primary_chunk_index=result.chunk_index,
                max_score=result.score,
                min_rank=orig_rank,
                content=result.content,
            )
            active[id(block)] = block
            claimed[seed_key] = block

        def _try_bridge(left: _ActiveBlock, right: _ActiveBlock) -> _ActiveBlock | None:
            nonlocal total_chars
            if left is right:
                return None
            if not _are_adjacent_compatible(left.chunks[-1], right.chunks[0]):
                return None
            merged_chunks = left.chunks + right.chunks
            merged_content = _stitch_chunks(merged_chunks)
            new_total = total_chars - len(left.content) - len(right.content) + len(merged_content)
            if new_total > max_chars:
                return None
            if (right.max_score, -right.min_rank) > (left.max_score, -left.min_rank):
                left.primary_chunk_index = right.primary_chunk_index
                left.max_score = right.max_score
                left.min_rank = right.min_rank
            left.chunks = merged_chunks
            left.content = merged_content
            total_chars = new_total
            del active[id(right)]
            for chunk in right.chunks:
                claimed[(left.document_id, chunk.chunk_index)] = left
            return left

        def _try_attach(
            block: _ActiveBlock, neighbor: ChunkRecord, *, forward: bool
        ) -> bool:
            nonlocal total_chars
            if forward:
                if not _are_adjacent_compatible(block.chunks[-1], neighbor):
                    return False
                new_chunks = [*block.chunks, neighbor]
            else:
                if not _are_adjacent_compatible(neighbor, block.chunks[0]):
                    return False
                new_chunks = [neighbor, *block.chunks]
            new_content = _stitch_chunks(new_chunks)
            new_total = total_chars - len(block.content) + len(new_content)
            if new_total > max_chars:
                return False
            block.chunks = new_chunks
            block.content = new_content
            total_chars = new_total
            claimed[(block.document_id, neighbor.chunk_index)] = block
            return True

        # Fuse contiguous compatible reserved seeds first (even when window == 0).
        by_doc: dict[UUID, list[_ActiveBlock]] = {}
        for block in active.values():
            by_doc.setdefault(block.document_id, []).append(block)
        for doc_blocks in by_doc.values():
            doc_blocks.sort(key=lambda item: item.chunks[0].chunk_index)
            current = doc_blocks[0]
            for nxt in doc_blocks[1:]:
                merged = _try_bridge(current, nxt)
                current = merged if merged is not None else nxt

        def _expand_step(
            doc_id: UUID, seed_idx: int, step: int, *, forward: bool
        ) -> bool:
            owner = claimed[(doc_id, seed_idx)]
            delta = step if forward else -step
            target_idx = seed_idx + delta
            if target_idx < 0:
                return False
            target_key = (doc_id, target_idx)
            target_owner = claimed.get(target_key)
            if target_owner is owner:
                return True
            if target_owner is not None:
                pair = (owner, target_owner) if forward else (target_owner, owner)
                return _try_bridge(*pair) is not None
            neighbor = fetched.get(target_key)
            expected_idx = (
                owner.chunks[-1].chunk_index + 1
                if forward
                else owner.chunks[0].chunk_index - 1
            )
            if (
                neighbor is None
                or target_idx != expected_idx
                or not _try_attach(owner, neighbor, forward=forward)
            ):
                return False
            adjacent_key = (doc_id, target_idx + (1 if forward else -1))
            adjacent_owner = claimed.get(adjacent_key)
            if adjacent_owner is not None and adjacent_owner is not owner:
                pair = (owner, adjacent_owner) if forward else (adjacent_owner, owner)
                _try_bridge(*pair)
            return True

        if window > 0 and self._chunk_store is not None:
            for _, result in reserved:
                forward_open = True
                backward_open = True
                for step in range(1, window + 1):
                    if forward_open:
                        forward_open = _expand_step(
                            result.document_id, result.chunk_index, step, forward=True
                        )
                    if backward_open:
                        backward_open = _expand_step(
                            result.document_id, result.chunk_index, step, forward=False
                        )

        return _order_sources_for_prompt(tuple(active.values()))
