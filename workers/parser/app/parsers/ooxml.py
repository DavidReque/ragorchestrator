import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from defusedxml import DefusedXmlException
from defusedxml import ElementTree as DefusedET

from app.parsers.base import PermanentProcessingError

MAX_ZIP_ENTRIES = 2000
MAX_ZIP_UNCOMPRESSED_BYTES = 100 * 1024 * 1024
MIN_ZIP_RATIO_CHECK_BYTES = 10 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 100


def validate_ooxml_archive(path: Path) -> None:
    target = Path(path)
    if not target.is_file():
        raise PermanentProcessingError(
            "could not read OOXML archive: path is not a file"
        )
    try:
        archive_size = target.stat().st_size
        with zipfile.ZipFile(target, "r") as zf:
            entries = zf.infolist()
            if len(entries) > MAX_ZIP_ENTRIES:
                raise PermanentProcessingError(
                    f"invalid OOXML archive: entry count exceeds {MAX_ZIP_ENTRIES}"
                )
            total_uncompressed = sum(info.file_size for info in entries)
            if total_uncompressed > MAX_ZIP_UNCOMPRESSED_BYTES:
                raise PermanentProcessingError(
                    "invalid OOXML archive: uncompressed size exceeds limit"
                )
            # Compare against actual file size on disk so forged headers cannot hide a zip bomb.
            if (
                total_uncompressed > MIN_ZIP_RATIO_CHECK_BYTES
                and (total_uncompressed - 1) // MAX_ZIP_COMPRESSION_RATIO
                >= archive_size
            ):
                raise PermanentProcessingError(
                    "invalid OOXML archive: compression ratio exceeds limit"
                )

            actual_read = 0
            for info in entries:
                lower_name = info.filename.lower()
                if not (lower_name.endswith(".xml") or lower_name.endswith(".rels")):
                    continue
                remaining = MAX_ZIP_UNCOMPRESSED_BYTES - actual_read
                with zf.open(info, "r") as stream:
                    raw = stream.read(remaining + 1)
                if len(raw) > remaining:
                    raise PermanentProcessingError(
                        "invalid OOXML archive: uncompressed XML exceeds limit"
                    )
                actual_read += len(raw)
                DefusedET.fromstring(raw)
    except PermanentProcessingError:
        raise
    except (
        DefusedXmlException,
        ET.ParseError,
        zipfile.BadZipFile,
        OSError,
        ValueError,
        RuntimeError,
    ) as exc:
        raise PermanentProcessingError(f"invalid OOXML archive: {exc}") from exc
