import pytest

from app.parsers.base import PermanentProcessingError
from app.parsers.html import HtmlParser
from app.parsers.text import TextParser


@pytest.mark.parametrize("filename", ["notes.txt", "readme.md"])
def test_text_parser_strips_utf8_bom_and_normalizes_newlines(tmp_path, filename):
    path = tmp_path / filename
    path.write_bytes(b"\xef\xbb\xbfLine 1\r\nLine 2\rLine 3\n")

    result = TextParser().parse(path)

    assert len(result.pages) == 1
    page = result.pages[0]
    assert page.page_number == 1
    assert page.text_content == "Line 1\nLine 2\nLine 3\n"
    assert page.metadata == {
        "dialect": "markdown-v1",
        "unit_type": "document",
        "char_count": len("Line 1\nLine 2\nLine 3\n"),
        "has_tables": False,
        "low_text_signal": False,
    }


@pytest.mark.parametrize("raw", [b"abc\x00def", b"\xff\xfe"])
def test_text_parser_rejects_nul_bytes_and_invalid_utf8(tmp_path, raw):
    path = tmp_path / "bad.txt"
    path.write_bytes(raw)

    with pytest.raises(PermanentProcessingError):
        TextParser().parse(path)


def test_text_parser_enforces_char_budget(tmp_path):
    path = tmp_path / "long.txt"
    path.write_text("123456", encoding="utf-8")

    with pytest.raises(PermanentProcessingError, match="character limit"):
        TextParser(max_chars=5).parse(path)


def test_html_parser_extracts_headings_paragraphs_lists_and_tables_and_strips_scripts(
    tmp_path,
):
    path = tmp_path / "page.html"
    path.write_text(
        """
        <html>
          <head>
            <style>body{color:red}</style>
            <script>alert(1)</script>
          </head>
          <body>
            <!-- secret comment -->
            <noscript>no js</noscript>
            <template><p>tpl</p></template>
            <h1>Title</h1>
            <p>Intro</p>
            <ul><li>Item 1</li></ul>
            <table>
              <tr><th>Col | A</th><th>Col B</th></tr>
              <tr><td>1</td><td>2</td></tr>
            </table>
          </body>
        </html>
        """,
        encoding="utf-8",
    )

    result = HtmlParser().parse(path)

    assert len(result.pages) == 1
    page = result.pages[0]
    assert page.page_number == 1
    assert page.metadata == {
        "dialect": "markdown-v1",
        "unit_type": "document",
        "char_count": len(page.text_content),
        "has_tables": True,
        "low_text_signal": False,
    }
    text = page.text_content
    assert "alert(1)" not in text
    assert "body{color:red}" not in text
    assert "secret comment" not in text
    assert "no js" not in text
    assert "tpl" not in text
    assert "# Title" in text
    assert "Intro" in text
    assert "- Item 1" in text
    assert "| Col \\| A | Col B |" in text
    assert "| --- | --- |" in text
    assert "| 1 | 2 |" in text


@pytest.mark.parametrize("raw", [b"<p>\x00</p>", b"<p>\xff</p>"])
def test_html_parser_rejects_invalid_utf8_and_nul(tmp_path, raw):
    path = tmp_path / "bad.html"
    path.write_bytes(raw)

    with pytest.raises(PermanentProcessingError):
        HtmlParser().parse(path)
