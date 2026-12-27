from app.parsers.pdf_layout import (
    LayoutItem,
    TextLine,
    classify_heading_level,
    compute_body_font_size,
    detect_repeated_margin_signatures,
    is_line_in_tables,
    normalize_margin_signature,
    order_page_items,
)


def test_is_line_in_tables_matches_center_within_tolerance_and_half_area_overlap():
    table = (100.0, 200.0, 300.0, 400.0)

    # Center sits 1.5 pt above the table edge (within default 2.0 pt tolerance).
    assert is_line_in_tables((120.0, 193.5, 180.0, 203.5), [table]) is True
    # Center sits outside tolerance, but 50% of line area overlaps the table.
    assert is_line_in_tables((120.0, 190.0, 180.0, 210.0), [table]) is True
    # Center sits 2.5 pt outside tolerance and overlap is below 50%.
    assert is_line_in_tables((120.0, 190.0, 180.0, 205.0), [table]) is False
    # Zero-area degenerate line outside tolerance must not match via 0 >= 0.
    assert is_line_in_tables((10.0, 10.0, 10.0, 10.0), [table]) is False
    # Clearly outside table bbox.
    assert is_line_in_tables((20.0, 50.0, 90.0, 62.0), [table]) is False
    assert is_line_in_tables((120.0, 220.0, 180.0, 232.0), []) is False


def test_compute_body_font_size_uses_char_weighted_half_point_mode():
    assert compute_body_font_size([]) == 11.0
    assert compute_body_font_size([[TextLine((0, 0, 10, 10), "   ", 14.0, False)]]) == 11.0

    pages = [
        [
            TextLine((0, 10, 200, 30), "Main Heading", 20.0, True),
            TextLine((0, 40, 300, 52), "a" * 40, 10.9, False),
            TextLine((0, 60, 300, 72), "b" * 45, 11.1, False),
            TextLine((0, 80, 150, 92), "c" * 30, 12.0, False),
        ]
    ]

    assert compute_body_font_size(pages) == 11.0


def test_detect_repeated_margin_signatures_filters_3plus_pages_and_skips_short_docs():
    assert normalize_margin_signature("  Page 12 of 40  ") == "page # of #"

    # Short 2-page document must never filter repeated headers or footers.
    short_pages = [
        [
            TextLine((40, 20, 200, 32), "Company Confidential", 9.0, False),
            TextLine((40, 760, 200, 772), "Page 1 of 2", 9.0, False),
        ],
        [
            TextLine((40, 20, 200, 32), "Company Confidential", 9.0, False),
            TextLine((40, 760, 200, 772), "Page 2 of 2", 9.0, False),
        ],
    ]
    assert detect_repeated_margin_signatures(short_pages, [800.0, 800.0]) == (
        frozenset(),
        frozenset(),
    )

    # 4-page document: top header on 3/4 (75%), footer on 4/4 (100%),
    # rare header on 2/4 (50% < 60%), and overlong line (> 120 chars).
    overlong = "X" * 121
    pages = [
        [
            TextLine((40, 20, 200, 32), "Company Confidential", 9.0, False),
            TextLine((40, 40, 200, 52), "Draft Watermark", 9.0, False),
            TextLine((40, 55, 500, 67), overlong, 9.0, False),
            TextLine((40, 760, 200, 772), "Page 1 of 4", 9.0, False),
        ],
        [
            TextLine((40, 20, 200, 32), "Company Confidential", 9.0, False),
            TextLine((40, 40, 200, 52), "Draft Watermark", 9.0, False),
            TextLine((40, 55, 500, 67), overlong, 9.0, False),
            TextLine((40, 760, 200, 772), "Page 2 of 4", 9.0, False),
        ],
        [
            TextLine((40, 20, 200, 32), "Company Confidential", 9.0, False),
            TextLine((40, 55, 500, 67), overlong, 9.0, False),
            TextLine((40, 760, 200, 772), "Page 3 of 4", 9.0, False),
        ],
        [
            TextLine((40, 55, 500, 67), overlong, 9.0, False),
            TextLine((40, 760, 200, 772), "Page 4 of 4", 9.0, False),
            # Duplicate of same signature on same page must not double-count.
            TextLine((40, 20, 200, 32), "Rare Top", 9.0, False),
            TextLine((300, 20, 400, 32), "Rare Top", 9.0, False),
            TextLine((300, 34, 400, 46), "Rare Top", 9.0, False),
        ],
    ]
    top_sigs, bottom_sigs = detect_repeated_margin_signatures(
        pages, [800.0, 800.0, 800.0, 800.0]
    )
    assert top_sigs == frozenset({"company confidential"})
    assert bottom_sigs == frozenset({"page # of #"})


def test_classify_heading_level_thresholds_and_punctuation_guards():
    assert classify_heading_level("Title", 14.5, False, 1, 10.0) == 1
    assert classify_heading_level("Section", 12.5, False, 1, 10.0) == 2
    assert classify_heading_level("Subsection", 11.2, False, 1, 10.0) == 3
    assert classify_heading_level("Bold Lead", 10.5, True, 1, 10.0) == 3
    assert classify_heading_level("Regular Lead", 10.5, False, 1, 10.0) is None
    assert classify_heading_level("Bold Too Long " + "a" * 90, 10.5, True, 1, 10.0) is None

    # Guards: > 2 lines, > 160 chars, existing '#', trailing '.', ',', ';'
    assert classify_heading_level("Too many lines", 16.0, True, 3, 10.0) is None
    assert classify_heading_level("A" * 161, 16.0, True, 1, 10.0) is None
    assert classify_heading_level("# Already Heading", 16.0, True, 1, 10.0) is None
    assert classify_heading_level("Ends with dot.", 16.0, True, 1, 10.0) is None
    assert classify_heading_level("Ends with comma,", 16.0, True, 1, 10.0) is None
    assert classify_heading_level("Ends with semi;", 16.0, True, 1, 10.0) is None


def test_order_page_items_2col_with_centered_heading_divider():
    banner = LayoutItem("text", (40, 20, 560, 50), "Full width report banner text")
    # Width 150 (< 0.55 * 600 = 330), crosses [252, 348] center band as heading.
    centered_heading = LayoutItem("heading", (225, 70, 375, 90), "Part II")
    left_1 = LayoutItem("text", (40, 110, 270, 160), "Left column first paragraph with plenty of words")
    right_1 = LayoutItem("text", (330, 115, 560, 165), "Right column first paragraph with plenty of words")
    left_2 = LayoutItem("text", (40, 180, 270, 230), "Left column second paragraph")
    right_2 = LayoutItem("text", (330, 185, 560, 235), "Right column second paragraph")

    ordered, multi_column = order_page_items(
        [right_2, left_1, centered_heading, right_1, banner, left_2], page_width=600.0
    )

    assert multi_column is True
    assert [item.text for item in ordered] == [
        banner.text,
        centered_heading.text,
        left_1.text,
        left_2.text,
        right_1.text,
        right_2.text,
    ]


def test_order_page_items_3col_prose_does_not_fragment_middle_column():
    # Middle column [215..375] crosses [252, 348] on page_width=600,
    # but kind="text" and width 160 < 330 so it must stay in the 3-column band.
    c1_a = LayoutItem("text", (30, 100, 190, 150), "Col 1 paragraph A with enough prose length")
    c1_b = LayoutItem("text", (30, 170, 190, 220), "Col 1 paragraph B")
    c2_a = LayoutItem("text", (215, 105, 375, 155), "Col 2 paragraph A with enough prose length")
    c2_b = LayoutItem("text", (215, 175, 375, 225), "Col 2 paragraph B")
    c3_a = LayoutItem("text", (400, 110, 560, 160), "Col 3 paragraph A with enough prose length")
    c3_b = LayoutItem("text", (400, 180, 560, 230), "Col 3 paragraph B")

    ordered, multi_column = order_page_items(
        [c3_b, c2_a, c1_b, c3_a, c1_a, c2_b], page_width=600.0
    )

    assert multi_column is True
    assert [item.text for item in ordered] == [
        c1_a.text,
        c1_b.text,
        c2_a.text,
        c2_b.text,
        c3_a.text,
        c3_b.text,
    ]


def test_order_page_items_single_column_sorts_top_to_bottom():
    items = [
        LayoutItem("text", (40, 220, 520, 260), "Third"),
        LayoutItem("text", (40, 40, 520, 80), "First"),
        LayoutItem("text", (40, 120, 520, 160), "Second"),
    ]

    ordered, multi_column = order_page_items(items, page_width=600.0)

    assert multi_column is False
    assert [item.text for item in ordered] == ["First", "Second", "Third"]
