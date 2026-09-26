import hashlib

import pytest

from app.chunker import PageInput, chunk_pages, normalize_pages


def test_short_page_produces_one_chunk_with_sha256():
    result = chunk_pages((PageInput(1, "hello"),), 4000, 400, "chars-v1")
    assert result[0].text_content == "hello"
    assert (result[0].page_start, result[0].page_end) == (1, 1)
    assert (result[0].char_start, result[0].char_end) == (0, 5)
    assert result[0].content_hash == hashlib.sha256(b"hello").hexdigest()


def test_empty_pages_do_not_create_empty_chunks():
    result = chunk_pages(
        (PageInput(1, ""), PageInput(2, "text")), 4000, 400, "chars-v1"
    )
    assert [chunk.text_content for chunk in result] == ["text"]
    assert result[0].page_start == result[0].page_end == 2


def test_long_text_prefers_paragraph_boundary_and_applies_overlap():
    text = "a" * 30 + "\n\n" + "b" * 30
    result = chunk_pages((PageInput(1, text),), 35, 5, "chars-v1")
    assert result[0].text_content.endswith("a" * 30)
    assert result[1].text_content[:5] == result[0].text_content[-5:]


def test_pages_are_normalized_and_offsets_are_global():
    result = chunk_pages(
        (PageInput(1, " one\r\n"), PageInput(2, "two ")), 100, 0, "chars-v1"
    )
    assert result[0].text_content == "one\n\ntwo"
    assert (result[0].char_start, result[0].char_end) == (0, 8)
    assert (result[0].page_start, result[0].page_end) == (1, 2)


def test_hard_split_when_no_separators():
    text = "x" * 100
    result = chunk_pages((PageInput(1, text),), 35, 0, "chars-v1")
    assert len(result) == 3
    assert result[0].text_content == "x" * 35
    assert result[1].text_content == "x" * 35
    assert result[2].text_content == "x" * 30
    for chunk in result[:2]:
        assert len(chunk.text_content) == 35


def test_chunk_index_consecutive_from_zero():
    text = "x" * 100
    result = chunk_pages((PageInput(1, text),), 35, 0, "chars-v1")
    assert [c.chunk_index for c in result] == [0, 1, 2]


def test_deterministic_content_hash_across_runs():
    pages = (PageInput(1, "hello"), PageInput(2, "world"))
    result1 = chunk_pages(pages, 4000, 400, "chars-v1")
    result2 = chunk_pages(pages, 4000, 400, "chars-v1")
    assert result1 == result2
    assert result1[0].content_hash == result2[0].content_hash


def test_value_error_for_non_positive_size():
    with pytest.raises(ValueError):
        chunk_pages((PageInput(1, "text"),), 0, 0, "chars-v1")
    with pytest.raises(ValueError):
        chunk_pages((PageInput(1, "text"),), -1, 0, "chars-v1")


def test_value_error_for_negative_overlap():
    with pytest.raises(ValueError):
        chunk_pages((PageInput(1, "text"),), 100, -1, "chars-v1")


def test_value_error_for_overlap_not_less_than_size():
    with pytest.raises(ValueError):
        chunk_pages((PageInput(1, "text"),), 100, 100, "chars-v1")
    with pytest.raises(ValueError):
        chunk_pages((PageInput(1, "text"),), 100, 101, "chars-v1")


def test_progress_guarantee_with_large_overlap():
    text = "a bcdefgh"
    result = chunk_pages((PageInput(1, text),), 5, 4, "chars-v1")
    assert result[0].text_content == "a"
    assert result[-1].char_end == len(text)
    for i in range(1, len(result)):
        assert result[i].char_start > result[i - 1].char_start


def test_normalize_pages_joins_and_tracks_ranges():
    pages = (PageInput(1, " one\r\n"), PageInput(2, "two "))
    text, ranges = normalize_pages(pages)
    assert text == "one\n\ntwo"
    assert ranges == ((0, 3, 1), (5, 8, 2))


def test_normalize_pages_skips_empty():
    pages = (PageInput(1, "  \t\n"), PageInput(2, "abc"), PageInput(3, ""))
    text, ranges = normalize_pages(pages)
    assert text == "abc"
    assert ranges == ((0, 3, 2),)


def test_all_empty_pages_yield_no_chunks():
    result = chunk_pages((PageInput(1, ""), PageInput(2, "   ")), 4000, 400, "chars-v1")
    assert result == ()
