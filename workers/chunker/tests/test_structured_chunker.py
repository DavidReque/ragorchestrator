import hashlib

from app.chunker import PageInput, chunk_pages
from app.structured import chunk_pages_structured


def _assert_sql_invariants(chunks, expected_version="structure-v1"):
    assert [chunk.chunk_index for chunk in chunks] == list(range(len(chunks)))
    for chunk in chunks:
        assert chunk.page_start >= 1
        assert chunk.page_end >= chunk.page_start
        assert 0 <= chunk.char_start < chunk.char_end
        assert chunk.content_hash == hashlib.sha256(
            chunk.text_content.encode("utf-8")
        ).hexdigest()
        assert chunk.chunker_version == expected_version


def _make_table(row_count: int) -> str:
    lines = ["| Col A | Col B |", "| --- | --- |"]
    for i in range(1, row_count + 1):
        lines.append(f"| Item {i:02d} | Value {i:02d} |")
    return "\n".join(lines)


def test_small_table_stays_atomic_instead_of_splitting():
    prose = "Intro prose. " * 6
    table = _make_table(3)
    pages = (PageInput(1, f"{prose.strip()}\n\n{table}"),)

    chunks = chunk_pages(pages, size_chars=120, overlap_chars=10, chunker_version="structure-v1")

    _assert_sql_invariants(chunks)
    assert len(chunks) == 2
    assert "Intro prose." in chunks[0].text_content
    assert "| Col A | Col B |" not in chunks[0].text_content
    assert chunks[1].text_content == table


def test_large_table_splits_by_rows_repeating_gfm_header_without_char_overlap():
    table = _make_table(12)
    pages = (PageInput(1, table),)

    chunks = chunk_pages(pages, size_chars=110, overlap_chars=20, chunker_version="structure-v1")

    _assert_sql_invariants(chunks)
    assert len(chunks) >= 3
    seen_rows: list[str] = []
    for chunk in chunks:
        lines = chunk.text_content.splitlines()
        assert lines[0] == "| Col A | Col B |"
        assert lines[1] == "| --- | --- |"
        for row in lines[2:]:
            assert row.startswith("| Item ") and row.endswith(" |")
            seen_rows.append(row)

    expected_rows = [f"| Item {i:02d} | Value {i:02d} |" for i in range(1, 13)]
    assert seen_rows == expected_rows


def test_oversized_single_table_row_and_tiny_window_make_forward_progress():
    wide_row = "| Wide | " + ("X" * 80) + " |"
    table = "\n".join(["| K | V |", "| --- | --- |", wide_row])
    pages = (PageInput(1, f"# Section\n\n{table}"),)

    chunks = chunk_pages(pages, size_chars=40, overlap_chars=5, chunker_version="structure-v1")

    _assert_sql_invariants(chunks)
    assert all("[Context:" not in chunk.text_content for chunk in chunks)
    assert any(wide_row in chunk.text_content for chunk in chunks)


def test_no_orphan_heading_and_context_breadcrumb_propagated():
    para1 = "Alpha revenue grew strongly across enterprise accounts this quarter."
    para2 = "Beta operating margins expanded due to disciplined cloud spend."
    doc = f"# Finance\n\n## Q3\n\n{para1}\n\n{para2}"
    pages = (PageInput(1, doc),)

    chunks = chunk_pages(pages, size_chars=120, overlap_chars=0, chunker_version="structure-v1")

    _assert_sql_invariants(chunks)
    assert len(chunks) >= 2
    assert chunks[0].text_content.startswith("# Finance\n\n## Q3\n\nAlpha revenue")
    assert chunks[1].text_content.startswith("[Context: Finance > Q3]\n\n")
    assert para2 in chunks[1].text_content

    # Breadcrumb prefix must stay capped to min(200, size_chars // 4).
    long_title = "Very Long Top Level Heading " * 6
    capped_doc = f"# {long_title.strip()}\n\n{para1}\n\n{para2}"
    capped = chunk_pages(
        (PageInput(1, capped_doc),), size_chars=100, overlap_chars=0, chunker_version="structure-v1"
    )
    _assert_sql_invariants(capped)
    for chunk in capped:
        if chunk.text_content.startswith("[Context: "):
            prefix = chunk.text_content.split("\n\n", 1)[0] + "\n\n"
            assert len(prefix) <= min(200, 100 // 4)


def test_sheet_and_slide_units_are_isolated_with_unit_label_and_reset_headings():
    xlsx_pages = (
        PageInput(
            1,
            "# Sales\n\n## Region\n\n| Area | Total |\n| --- | --- |\n| North | 10 |",
            metadata={"unit_type": "sheet", "unit_label": "Sales"},
        ),
        PageInput(
            2,
            "| Cost | Total |\n| --- | --- |\n| Hosting | 5 |",
            metadata={"unit_type": "sheet", "unit_label": "Costs"},
        ),
    )
    sheet_chunks = chunk_pages(
        xlsx_pages, size_chars=4000, overlap_chars=400, chunker_version="structure-v1"
    )
    _assert_sql_invariants(sheet_chunks)
    assert len(sheet_chunks) == 2
    assert sheet_chunks[0].page_start == sheet_chunks[0].page_end == 1
    assert "[Context:" not in sheet_chunks[0].text_content
    assert sheet_chunks[1].page_start == sheet_chunks[1].page_end == 2
    assert sheet_chunks[1].text_content.startswith("[Context: Costs]\n\n")
    assert "Region" not in sheet_chunks[1].text_content

    pptx_pages = (
        PageInput(
            1,
            "# Overview\n\nFirst slide bullet text.",
            metadata={"unit_type": "slide", "unit_label": "Overview"},
        ),
        PageInput(
            2,
            "Second slide standalone body text.",
            metadata={"unit_type": "slide"},
        ),
    )
    slide_chunks = chunk_pages(
        pptx_pages, size_chars=4000, overlap_chars=400, chunker_version="structure-v1"
    )
    _assert_sql_invariants(slide_chunks)
    assert len(slide_chunks) == 2
    assert slide_chunks[0].page_start == slide_chunks[0].page_end == 1
    assert slide_chunks[1].page_start == slide_chunks[1].page_end == 2
    assert "Overview" not in slide_chunks[1].text_content


def test_narrative_overlap_excludes_context_prefix_and_stops_at_tables():
    para1 = "word1 word2 word3 word4 word5 word6 word7 word8 word9 word10"
    para2 = "next1 next2 next3 next4 next5 next6 next7 next8 next9 next10"
    table = _make_table(2)
    para3 = "after1 after2 after3 after4 after5 after6 after7 after8"
    doc = f"# Guide\n\n{para1}\n\n{para2}\n\n{table}\n\n{para3}"

    chunks = chunk_pages(
        (PageInput(1, doc),), size_chars=100, overlap_chars=24, chunker_version="structure-v1"
    )

    _assert_sql_invariants(chunks)
    # Chunk 1 continues narrative from chunk 0 with clean suffix overlap (no nested [Context:]).
    assert chunks[1].text_content.startswith("[Context: Guide]\n\n")
    body1 = chunks[1].text_content.removeprefix("[Context: Guide]\n\n")
    assert "[Context:" not in body1
    assert any(word in body1 for word in ("word8", "word9", "word10"))

    # Table chunk neither inherits prose overlap nor leaks rows into the following prose chunk.
    table_chunks = [c for c in chunks if "| Col A | Col B |" in c.text_content]
    assert len(table_chunks) == 1
    assert "next10" not in table_chunks[0].text_content
    after_chunk = chunks[-1]
    assert "after1" in after_chunk.text_content
    assert "| Item 02 |" not in after_chunk.text_content


def test_sql_invariants_and_determinism_on_multipage_structured_doc():
    assert chunk_pages((PageInput(1, ""), PageInput(2, "   ")), 4000, 400, "structure-v1") == ()

    pages = (
        PageInput(1, "# Report\n\nExecutive summary paragraph.\n\n" + _make_table(6), metadata={"unit_type": "page"}),
        PageInput(2, "## Appendix\n\nMore details on page two.\n\nFinal closing note.", metadata={"unit_type": "page"}),
    )
    first = chunk_pages_structured(pages, size_chars=180, overlap_chars=20, chunker_version="structure-v1")
    second = chunk_pages(pages, size_chars=180, overlap_chars=20, chunker_version="structure-v1")

    assert first == second
    assert len(first) >= 2
    _assert_sql_invariants(first)


def test_chars_v1_dispatch_remains_unchanged():
    text = "# Title\n\n" + ("a" * 30) + "\n\n" + _make_table(3)
    pages = (PageInput(1, text),)

    chunks = chunk_pages(pages, size_chars=45, overlap_chars=5, chunker_version="chars-v1")

    _assert_sql_invariants(chunks, expected_version="chars-v1")
    assert all("[Context:" not in chunk.text_content for chunk in chunks)
    # chars-v1 follows fixed window slicing and cuts directly through the table.
    assert chunks[0].char_start == 0
    assert chunks[1].text_content[:5] == chunks[0].text_content[-5:]
