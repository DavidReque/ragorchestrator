import zipfile

import docx
import openpyxl
import pytest
from pptx import Presentation
from pptx.util import Inches

from app.parsers.base import PermanentProcessingError
from app.parsers.docx import DocxParser
from app.parsers.ooxml import MAX_ZIP_ENTRIES, validate_ooxml_archive
from app.parsers.pptx import PptxParser
from app.parsers.xlsx import XlsxParser


def test_docx_preserves_interleaved_order_and_escapes_table_cells(tmp_path):
    path = tmp_path / "sample.docx"
    document = docx.Document()
    document.add_heading("Heading", level=1)
    document.add_paragraph("Intro paragraph")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "A | B"
    table.cell(0, 1).text = "Col 2"
    table.cell(1, 0).text = "line1\nline2"
    table.cell(1, 1).text = "val"
    document.add_paragraph("Closing paragraph")
    document.save(path)

    result = DocxParser().parse(path)

    assert len(result.pages) == 1
    page = result.pages[0]
    text = page.text_content
    assert page.page_number == 1
    assert page.metadata == {
        "dialect": "markdown-v1",
        "unit_type": "document",
        "char_count": len(text),
        "has_tables": True,
        "low_text_signal": False,
    }
    assert "| A \\| B | Col 2 |" in text
    assert "| --- | --- |" in text
    assert "| line1 line2 | val |" in text
    assert (
        text.index("# Heading")
        < text.index("Intro paragraph")
        < text.index("| A \\| B | Col 2 |")
        < text.index("Closing paragraph")
    )


def test_xlsx_extracts_sheets_as_1_based_units_with_labels(tmp_path):
    path = tmp_path / "metrics.xlsx"
    workbook = openpyxl.Workbook()
    revenue = workbook.active
    revenue.title = "Q3 Revenue"
    revenue.append(["Item", "Amount", None])
    revenue.append(["Widget", 100, None])
    revenue.append([None, None, None])
    workbook.create_sheet("Empty")
    workbook.save(path)
    workbook.close()

    result = XlsxParser().parse(path)

    assert len(result.pages) == 2
    sheet1, sheet2 = result.pages
    assert sheet1.page_number == 1
    assert sheet1.metadata["unit_type"] == "sheet"
    assert sheet1.metadata["unit_label"] == "Q3 Revenue"
    assert sheet1.metadata["has_tables"] is True
    assert sheet1.metadata["low_text_signal"] is False
    assert sheet1.text_content == (
        "# Q3 Revenue\n\n| Item | Amount |\n| --- | --- |\n| Widget | 100 |"
    )

    assert sheet2.page_number == 2
    assert sheet2.metadata["unit_type"] == "sheet"
    assert sheet2.metadata["unit_label"] == "Empty"
    assert sheet2.metadata["has_tables"] is False
    assert sheet2.metadata["low_text_signal"] is False
    assert sheet2.text_content == ""


def test_xlsx_enforces_sheet_row_and_col_limits(tmp_path):
    path = tmp_path / "limits.xlsx"
    workbook = openpyxl.Workbook()
    ws1 = workbook.active
    ws1.title = "First"
    ws1.append(["a", "b", "c"])
    ws1.append(["d", "e", "f"])
    ws1.append(["g", "h", "i"])
    workbook.create_sheet("Second")
    workbook.save(path)
    workbook.close()

    with pytest.raises(PermanentProcessingError, match="sheet"):
        XlsxParser(max_sheets=1).parse(path)

    with pytest.raises(PermanentProcessingError, match="row"):
        XlsxParser(max_rows=2).parse(path)

    with pytest.raises(PermanentProcessingError, match="column"):
        XlsxParser(max_cols=2).parse(path)


def test_pptx_extracts_slides_tables_and_speaker_notes(tmp_path):
    path = tmp_path / "deck.pptx"
    presentation = Presentation()

    slide1 = presentation.slides.add_slide(presentation.slide_layouts[1])
    slide1.shapes.title.text = "Overview"
    slide1.placeholders[1].text = "First bullet"
    slide1.notes_slide.notes_text_frame.text = "Speaker note text"

    slide2 = presentation.slides.add_slide(presentation.slide_layouts[5])
    slide2.shapes.title.text = "Metrics"
    table = slide2.shapes.add_table(2, 2, Inches(1), Inches(2), Inches(6), Inches(2)).table
    table.cell(0, 0).text = "KPI"
    table.cell(0, 1).text = "Score"
    table.cell(1, 0).text = "Recall"
    table.cell(1, 1).text = "0.95"

    presentation.save(path)

    result = PptxParser().parse(path)

    assert len(result.pages) == 2
    p1, p2 = result.pages
    assert p1.page_number == 1
    assert p1.metadata["unit_type"] == "slide"
    assert p1.metadata["unit_label"] == "Overview"
    assert p1.metadata["has_tables"] is False
    assert "# Overview" in p1.text_content
    assert "First bullet" in p1.text_content
    assert "## Notes\n\nSpeaker note text" in p1.text_content

    assert p2.page_number == 2
    assert p2.metadata["unit_type"] == "slide"
    assert p2.metadata["unit_label"] == "Metrics"
    assert p2.metadata["has_tables"] is True
    assert "# Metrics" in p2.text_content
    assert "| KPI | Score |" in p2.text_content
    assert "| --- | --- |" in p2.text_content
    assert "| Recall | 0.95 |" in p2.text_content


def test_pptx_rejects_zero_slides(tmp_path):
    path = tmp_path / "empty.pptx"
    Presentation().save(path)

    with pytest.raises(PermanentProcessingError, match="no slides"):
        PptxParser().parse(path)


def test_ooxml_rejects_dtd_and_xxe_xml_bomb(tmp_path):
    path = tmp_path / "xxe.docx"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr(
            "word/document.xml",
            '<!DOCTYPE foo [<!ENTITY xxe "boom">]><w:document>&xxe;</w:document>',
        )

    with pytest.raises(PermanentProcessingError):
        DocxParser().parse(path)


def test_ooxml_rejects_zip_bomb_entry_limit_and_ratio(tmp_path):
    many_entries = tmp_path / "many.docx"
    with zipfile.ZipFile(many_entries, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for i in range(MAX_ZIP_ENTRIES + 1):
            zf.writestr(f"part_{i}.xml", "<x/>")

    with pytest.raises(PermanentProcessingError, match="entry count"):
        validate_ooxml_archive(many_entries)

    ratio_bomb = tmp_path / "bomb.docx"
    with zipfile.ZipFile(ratio_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", "<Types/>")
        zf.writestr("word/document.xml", b"\x00" * (12 * 1024 * 1024))

    with pytest.raises(PermanentProcessingError, match="ratio"):
        validate_ooxml_archive(ratio_bomb)
