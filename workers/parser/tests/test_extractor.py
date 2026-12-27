from pathlib import Path

import fitz
import pytest

from app.extractor import (
    PermanentProcessingError,
    extract_pdf,
    resolve_storage_path,
)


@pytest.fixture
def upload_dir(tmp_path):
    return tmp_path / "uploads"


@pytest.fixture
def two_page_pdf(upload_dir):
    upload_dir.mkdir()
    path = upload_dir / "document.pdf"
    document = fitz.open()
    try:
        page = document.new_page()
        page.insert_text((72, 72), "text on the first page")
        document.new_page()
        document.save(path)
    finally:
        document.close()
    return path


def test_extract_pdf_returns_text_and_page_metadata(two_page_pdf):
    result = extract_pdf(two_page_pdf)

    assert len(result.pages) == 2
    assert "first page" in result.pages[0].text_content
    assert result.pages[1].text_content == ""
    assert result.pages[0].metadata["char_count"] > 0
    assert result.pages[0].metadata["width"] > 0
    assert result.pages[0].metadata["height"] > 0
    assert result.pages[0].metadata["rotation"] == 0
    assert result.pages[0].metadata["dialect"] == "markdown-v1"
    assert result.pages[0].metadata["unit_type"] == "page"
    assert result.pages[0].metadata["has_tables"] is False
    assert result.pages[0].metadata["low_text_signal"] is False
    assert result.pages[1].metadata["dialect"] == "markdown-v1"
    assert result.pages[1].metadata["unit_type"] == "page"
    assert result.pages[1].metadata["has_tables"] is False
    assert result.pages[1].metadata["low_text_signal"] is False
    assert all(isinstance(value, str) for value in result.metadata.values())


def test_extract_pdf_flags_low_text_signal_on_image_only_page(tmp_path):
    path = tmp_path / "scan.pdf"
    document = fitz.open()
    try:
        page = document.new_page()
        pixmap = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 1, 1), False)
        pixmap.set_rect(pixmap.irect, (255, 255, 255))
        page.insert_image(fitz.Rect(10, 10, 50, 50), stream=pixmap.tobytes("png"))
        document.save(path)
    finally:
        document.close()

    result = extract_pdf(path)

    assert len(result.pages) == 1
    assert result.pages[0].metadata["low_text_signal"] is True


def test_extract_pdf_rejects_exceeding_char_budget(two_page_pdf, monkeypatch):
    from app.parsers import pdf as pdf_parser

    monkeypatch.setattr(pdf_parser, "MAX_EXTRACTED_CHARS", 5)

    with pytest.raises(PermanentProcessingError, match="character limit"):
        extract_pdf(two_page_pdf)


def test_resolve_storage_path_rejects_escape(upload_dir):
    upload_dir.mkdir()

    with pytest.raises(ValueError, match="outside upload directory"):
        resolve_storage_path(upload_dir, str(upload_dir / ".." / "secret.pdf"))


def test_resolve_storage_path_rejects_symlink_outside_upload_directory(
    upload_dir, tmp_path
):
    upload_dir.mkdir()
    outside_path = tmp_path / "secret.pdf"
    outside_path.write_bytes(b"not available through the upload root")
    link_path = upload_dir / "linked.pdf"
    try:
        link_path.symlink_to(outside_path)
    except OSError as exc:
        if getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege is unavailable")
        raise

    with pytest.raises(ValueError, match="outside upload directory"):
        resolve_storage_path(upload_dir, str(link_path))


def test_extract_pdf_rejects_missing_file(tmp_path):
    with pytest.raises(PermanentProcessingError, match="could not read PDF"):
        extract_pdf(tmp_path / "missing.pdf")


def test_extract_pdf_rejects_invalid_pdf_bytes(tmp_path):
    path = tmp_path / "invalid.pdf"
    path.write_bytes(b"not a PDF")

    with pytest.raises(PermanentProcessingError, match="invalid PDF"):
        extract_pdf(path)


def test_extract_pdf_rejects_invalid_file_read(tmp_path):
    with pytest.raises(PermanentProcessingError, match="could not read PDF"):
        extract_pdf(Path(tmp_path))


def test_extract_pdf_renders_native_table_as_markdown_without_duplication(tmp_path):
    path = tmp_path / "table.pdf"
    document = fitz.open()
    try:
        page = document.new_page(width=600, height=800)
        page.insert_text((60, 70), "Intro paragraph above", fontsize=11)

        # Draw a crisp 3x2 bordered grid (header + 2 data rows).
        xs = [60, 220, 380]
        ys = [120, 155, 190, 225]
        page.draw_rect(fitz.Rect(xs[0], ys[0], xs[-1], ys[-1]), color=(0, 0, 0), width=1)
        page.draw_line((xs[1], ys[0]), (xs[1], ys[-1]), color=(0, 0, 0), width=1)
        for y in ys[1:-1]:
            page.draw_line((xs[0], y), (xs[-1], y), color=(0, 0, 0), width=1)

        rows = [("Metric", "Value"), ("Revenue", "42M"), ("Margin", "18%")]
        for row_idx, (col_a, col_b) in enumerate(rows):
            baseline_y = ys[row_idx] + 22
            page.insert_text((xs[0] + 10, baseline_y), col_a, fontsize=11)
            page.insert_text((xs[1] + 10, baseline_y), col_b, fontsize=11)

        page.insert_text((60, 280), "Footer note below", fontsize=11)
        document.save(path)
    finally:
        document.close()

    result = extract_pdf(path)

    page_result = result.pages[0]
    text = page_result.text_content
    assert page_result.metadata["has_tables"] is True
    assert "Intro paragraph above" in text
    assert "Footer note below" in text
    assert "| Metric | Value |" in text
    assert "| --- | --- |" in text
    assert "| Revenue | 42M |" in text
    assert "| Margin | 18% |" in text
    for cell in ("Metric", "Value", "Revenue", "42M", "Margin", "18%"):
        assert text.count(cell) == 1


def test_extract_pdf_orders_two_column_page_left_before_right(tmp_path):
    path = tmp_path / "two_col.pdf"
    document = fitz.open()
    try:
        page = document.new_page(width=600, height=800)
        page.insert_text((80, 60), "Full Width Report Title Spanning Across Page Center", fontsize=18)
        # Interleave left- and right-column insertions so naive order scrambles columns.
        left_lines = [
            (130, "LEFT_ONE alpha paragraph content"),
            (180, "LEFT_TWO beta paragraph content"),
            (230, "LEFT_THREE gamma paragraph content"),
        ]
        right_lines = [
            (135, "RIGHT_ONE delta paragraph content"),
            (185, "RIGHT_TWO epsilon paragraph content"),
            (235, "RIGHT_THREE zeta paragraph content"),
        ]
        for (ly, ltext), (ry, rtext) in zip(left_lines, right_lines):
            page.insert_text((40, ly), ltext, fontsize=10)
            page.insert_text((330, ry), rtext, fontsize=10)
        document.save(path)
    finally:
        document.close()

    result = extract_pdf(path)

    page_result = result.pages[0]
    text = page_result.text_content
    assert page_result.metadata["multi_column"] is True
    positions = [
        text.index("Full Width Report Title"),
        text.index("LEFT_ONE"),
        text.index("LEFT_TWO"),
        text.index("LEFT_THREE"),
        text.index("RIGHT_ONE"),
        text.index("RIGHT_TWO"),
        text.index("RIGHT_THREE"),
    ]
    assert positions == sorted(positions)


def test_extract_pdf_detects_typographic_headings(tmp_path):
    path = tmp_path / "headings.pdf"
    document = fitz.open()
    try:
        page = document.new_page(width=600, height=800)
        page.insert_text((60, 80), "Quarterly Summary", fontsize=18)
        page.insert_text((60, 125), "Revenue Breakdown", fontsize=14)
        page.insert_text(
            (60, 160),
            "This body paragraph contains regular prose explaining quarterly trends in detail.",
            fontsize=10,
        )
        page.insert_text(
            (60, 185),
            "Another plain body sentence continues the discussion with steady operating results.",
            fontsize=10,
        )
        document.save(path)
    finally:
        document.close()

    result = extract_pdf(path)

    lines = [line.strip() for line in result.pages[0].text_content.splitlines() if line.strip()]
    assert "# Quarterly Summary" in lines
    assert "## Revenue Breakdown" in lines
    body_lines = [line for line in lines if "body paragraph" in line or "plain body sentence" in line]
    assert len(body_lines) == 2
    assert all(not line.startswith("#") for line in body_lines)


def test_extract_pdf_filters_repeated_headers_and_footers_on_multipage_doc(tmp_path):
    four_page_path = tmp_path / "four_pages.pdf"
    document = fitz.open()
    try:
        for page_num in range(1, 5):
            page = document.new_page(width=600, height=800)
            page.insert_text((60, 35), "Acme Corp Report", fontsize=9)
            page.insert_text((60, 220), f"Unique body content for page {page_num}.", fontsize=11)
            page.insert_text((60, 770), f"Page {page_num} of 4", fontsize=9)
        document.save(four_page_path)
    finally:
        document.close()

    four_result = extract_pdf(four_page_path)
    assert len(four_result.pages) == 4
    for page_num, page_result in enumerate(four_result.pages, start=1):
        assert "Acme Corp Report" not in page_result.text_content
        assert f"Page {page_num} of 4" not in page_result.text_content
        assert f"Unique body content for page {page_num}." in page_result.text_content

    two_page_path = tmp_path / "two_pages.pdf"
    document = fitz.open()
    try:
        for page_num in range(1, 3):
            page = document.new_page(width=600, height=800)
            page.insert_text((60, 35), "Acme Corp Report", fontsize=9)
            page.insert_text((60, 220), f"Short doc body {page_num}.", fontsize=11)
        document.save(two_page_path)
    finally:
        document.close()

    two_result = extract_pdf(two_page_path)
    assert len(two_result.pages) == 2
    for page_result in two_result.pages:
        assert "Acme Corp Report" in page_result.text_content


def test_extract_pdf_falls_back_gracefully_when_find_tables_raises(tmp_path, monkeypatch):
    path = tmp_path / "vector_quirk.pdf"
    document = fitz.open()
    try:
        page = document.new_page(width=600, height=800)
        page.insert_text((60, 100), "Resilient body text remains intact", fontsize=11)
        document.save(path)
    finally:
        document.close()

    def _raise_bad_vector(self, *args, **kwargs):
        raise RuntimeError("bad vector")

    monkeypatch.setattr(fitz.Page, "find_tables", _raise_bad_vector)

    result = extract_pdf(path)

    assert len(result.pages) == 1
    assert "Resilient body text remains intact" in result.pages[0].text_content
    assert result.pages[0].metadata["has_tables"] is False


class _FakeOCRProvider:
    def __init__(
        self,
        *,
        enabled: bool = True,
        engine_name: str = "tesseract",
        dpi: int = 200,
        max_pages_per_doc: int = 20,
        page_timeout_seconds: int = 15,
        doc_timeout_seconds: int = 240,
        response: str = "",
        on_call=None,
    ) -> None:
        self.enabled = enabled
        self.engine_name = engine_name
        self.dpi = dpi
        self.max_pages_per_doc = max_pages_per_doc
        self.page_timeout_seconds = page_timeout_seconds
        self.doc_timeout_seconds = doc_timeout_seconds
        self._response = response
        self._on_call = on_call
        self.calls = 0
        self.timeouts: list[float | None] = []
        self.images: list[bytes] = []

    def extract_text(
        self, image_png: bytes, *, timeout_seconds: float | None = None
    ) -> str:
        self.calls += 1
        self.images.append(image_png)
        self.timeouts.append(timeout_seconds)
        if self._on_call is not None:
            self._on_call()
        return self._response


def _add_scanned_page(document: fitz.Document, label: str, *, width: float = 600, height: float = 800):
    source = fitz.open()
    try:
        src_page = source.new_page(width=200, height=80)
        src_page.insert_text((10, 45), label, fontsize=14)
        pixmap = src_page.get_pixmap(dpi=72)
    finally:
        source.close()
    page = document.new_page(width=width, height=height)
    page.insert_image(page.rect, pixmap=pixmap)
    return page


def test_pdf_parser_with_noop_ocr_sets_ocr_applied_false(tmp_path):
    from app.parsers.pdf import PdfParser

    path = tmp_path / "scanned.pdf"
    document = fitz.open()
    try:
        _add_scanned_page(document, "Scanned body")
        document.save(path)
    finally:
        document.close()

    result = PdfParser().parse(path)

    page = result.pages[0]
    assert page.metadata["low_text_signal"] is True
    assert page.metadata["ocr_applied"] is False
    assert "ocr_engine" not in page.metadata


def test_pdf_parser_runs_ocr_selectively_only_on_scanned_pages_in_mixed_pdf(tmp_path):
    from app.parsers.pdf import PdfParser

    path = tmp_path / "mixed.pdf"
    document = fitz.open()
    try:
        digital = document.new_page(width=600, height=800)
        digital.insert_text(
            (60, 80),
            "Digital page with plenty of native searchable contract text.",
            fontsize=11,
        )
        _add_scanned_page(document, "Scanned contract clause")
        document.save(path)
    finally:
        document.close()

    fake_ocr = _FakeOCRProvider(response="Scanned contract clause")
    result = PdfParser(ocr_provider=fake_ocr).parse(path)

    assert fake_ocr.calls == 1
    assert result.pages[0].metadata["ocr_applied"] is False
    assert "ocr_engine" not in result.pages[0].metadata
    assert result.pages[1].text_content == "Scanned contract clause"
    assert result.pages[1].metadata["low_text_signal"] is True
    assert result.pages[1].metadata["ocr_applied"] is True
    assert result.pages[1].metadata["ocr_engine"] == "tesseract"
    assert result.pages[1].metadata["char_count"] == len("Scanned contract clause")


def test_pdf_parser_fails_fast_when_scanned_pages_exceed_max_pages_per_doc(tmp_path):
    from app.parsers.pdf import PdfParser

    path = tmp_path / "three_scans.pdf"
    document = fitz.open()
    try:
        for idx in range(1, 4):
            _add_scanned_page(document, f"Scan {idx}")
        document.save(path)
    finally:
        document.close()

    fake_ocr = _FakeOCRProvider(max_pages_per_doc=2, response="Ignored")
    with pytest.raises(PermanentProcessingError, match="OCR page limit exceeded"):
        PdfParser(ocr_provider=fake_ocr).parse(path)

    assert fake_ocr.calls == 0


def test_pdf_parser_enforces_cumulative_document_ocr_timeout(tmp_path):
    from app.parsers.pdf import PdfParser

    path = tmp_path / "slow_scans.pdf"
    document = fitz.open()
    try:
        for idx in range(1, 4):
            _add_scanned_page(document, f"Slow scan {idx}")
        document.save(path)
    finally:
        document.close()

    now = [0.0]

    def _advance():
        now[0] += 6.0

    fake_ocr = _FakeOCRProvider(
        page_timeout_seconds=15,
        doc_timeout_seconds=10,
        response="Partial text",
        on_call=_advance,
    )
    with pytest.raises(PermanentProcessingError, match="OCR document timeout exceeded"):
        PdfParser(ocr_provider=fake_ocr, clock=lambda: now[0]).parse(path)

    assert fake_ocr.calls == 2
    assert fake_ocr.timeouts == [10.0, 4.0]


def test_pdf_parser_clamps_pixmap_pixels_on_giant_mediabox(tmp_path):
    from app.parsers.pdf import PdfParser

    path = tmp_path / "giant.pdf"
    document = fitz.open()
    try:
        _add_scanned_page(document, "Giant page", width=10000, height=10000)
        document.save(path)
    finally:
        document.close()

    fake_ocr = _FakeOCRProvider(dpi=200, response="Giant OCR")
    PdfParser(ocr_provider=fake_ocr).parse(path)

    assert fake_ocr.calls == 1
    pix = fitz.Pixmap(fake_ocr.images[0])
    assert pix.width * pix.height <= PdfParser.OCR_MAX_IMAGE_PIXELS
