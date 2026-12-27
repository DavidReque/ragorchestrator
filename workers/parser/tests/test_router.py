import docx
import fitz
import openpyxl
import pytest
from pptx import Presentation

from app.extractor import extract_document as reexported_extract_document
from app.parsers.base import PermanentProcessingError
from app.parsers.router import (
    MIME_DOCX,
    MIME_HTML,
    MIME_MARKDOWN,
    MIME_PDF,
    MIME_PLAIN,
    MIME_PPTX,
    MIME_XLSX,
    extract_document,
)


def _create_pdf(path):
    document = fitz.open()
    try:
        page = document.new_page()
        page.insert_text((72, 72), "hello pdf")
        document.save(path)
    finally:
        document.close()


def _create_docx(path):
    document = docx.Document()
    document.add_paragraph("hello docx")
    document.save(path)


def _create_xlsx(path):
    workbook = openpyxl.Workbook()
    ws = workbook.active
    ws.title = "Sheet1"
    ws.append(["Col", "Val"])
    ws.append(["hello", "xlsx"])
    workbook.save(path)
    workbook.close()


def _create_pptx(path):
    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide.shapes.title.text = "hello pptx"
    presentation.save(path)


def test_router_dispatches_all_seven_canonical_mimes(tmp_path):
    assert reexported_extract_document is extract_document

    pdf_path = tmp_path / "a.pdf"
    docx_path = tmp_path / "b.docx"
    xlsx_path = tmp_path / "c.xlsx"
    pptx_path = tmp_path / "d.pptx"
    html_path = tmp_path / "e.html"
    md_path = tmp_path / "f.md"
    txt_path = tmp_path / "g.txt"

    _create_pdf(pdf_path)
    _create_docx(docx_path)
    _create_xlsx(xlsx_path)
    _create_pptx(pptx_path)
    html_path.write_text("<h1>hello html</h1>", encoding="utf-8")
    md_path.write_text("# hello md\n", encoding="utf-8")
    txt_path.write_text("hello txt\n", encoding="utf-8")

    cases = [
        (pdf_path, MIME_PDF, "page"),
        (docx_path, MIME_DOCX, "document"),
        (xlsx_path, MIME_XLSX, "sheet"),
        (pptx_path, MIME_PPTX, "slide"),
        (html_path, MIME_HTML, "document"),
        (md_path, MIME_MARKDOWN, "document"),
        (txt_path, MIME_PLAIN, "document"),
    ]
    for path, mime, expected_unit_type in cases:
        result = extract_document(path, mime)
        assert len(result.pages) >= 1
        assert result.pages[0].text_content.strip() != ""
        assert result.pages[0].metadata["unit_type"] == expected_unit_type


def test_router_normalizes_mime_parameters_and_falls_back_on_none(tmp_path):
    html_path = tmp_path / "page.bin"
    html_path.write_text("<h1>Hello</h1>", encoding="utf-8")
    html_result = extract_document(html_path, " Text/HTML; charset=utf-8 ")
    assert html_result.pages[0].text_content == "# Hello"

    pdf_path = tmp_path / "doc.pdf"
    _create_pdf(pdf_path)
    pdf_result = extract_document(pdf_path, None)
    assert pdf_result.pages[0].metadata["unit_type"] == "page"
    assert "hello pdf" in pdf_result.pages[0].text_content

    with pytest.raises(PermanentProcessingError, match="unsupported content type"):
        extract_document(pdf_path, "image/png")


def test_build_router_injects_ocr_provider_for_pdf(tmp_path):
    from app.parsers.router import build_router

    class _FakeOCR:
        enabled = True
        engine_name = "tesseract"
        dpi = 200
        max_pages_per_doc = 5
        page_timeout_seconds = 15
        doc_timeout_seconds = 60

        def __init__(self):
            self.calls = 0

        def extract_text(self, image_png, *, timeout_seconds=None):
            self.calls += 1
            return "OCR from router"

    src = fitz.open()
    try:
        src_page = src.new_page(width=200, height=80)
        src_page.insert_text((10, 40), "Scan", fontsize=14)
        pixmap = src_page.get_pixmap(dpi=72)
    finally:
        src.close()

    scanned_pdf = tmp_path / "scan.pdf"
    doc = fitz.open()
    try:
        page = doc.new_page(width=600, height=800)
        page.insert_image(page.rect, pixmap=pixmap)
        doc.save(scanned_pdf)
    finally:
        doc.close()

    fake_ocr = _FakeOCR()
    result = build_router(ocr_provider=fake_ocr).parse(scanned_pdf, MIME_PDF)

    assert fake_ocr.calls == 1
    assert result.pages[0].text_content == "OCR from router"
    assert result.pages[0].metadata["ocr_applied"] is True
    assert result.pages[0].metadata["ocr_engine"] == "tesseract"
