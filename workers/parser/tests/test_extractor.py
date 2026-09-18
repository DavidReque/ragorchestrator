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
    assert all(isinstance(value, str) for value in result.metadata.values())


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
