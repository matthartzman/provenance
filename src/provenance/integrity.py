"""File-integrity checks run before every scan.

Guards against truncated or corrupt DOCX files and OneDrive cloud-only
placeholders, so the tool never scores a partial manuscript.
"""

from __future__ import annotations

import os
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

# Windows attributes that OneDrive sets on cloud-only (dehydrated) files.
_FILE_ATTRIBUTE_OFFLINE = 0x1000
_FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS = 0x400000
_REQUIRED_PARTS = ("[Content_Types].xml", "word/document.xml")
_DOCUMENT_PART = "word/document.xml"


@dataclass
class IntegrityReport:
    path: Path
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def is_cloud_only(path: Path) -> bool:
    """True when the file is an OneDrive placeholder whose bytes are not local.

    ``st_file_attributes`` exists only on Windows; elsewhere this returns False.
    Reading the attributes does not trigger a download.
    """
    attrs = getattr(os.stat(path), "st_file_attributes", 0)
    return bool(attrs & (_FILE_ATTRIBUTE_OFFLINE | _FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS))


def check_docx(path: str | Path, expected_size: int | None = None) -> IntegrityReport:
    """Check that a DOCX is complete and readable.

    ``expected_size`` is the size of the source file (for example the copy in
    OneDrive); a mismatch means the working copy is incomplete.
    """
    path = Path(path)
    report = IntegrityReport(path)

    if not path.is_file():
        report.problems.append("file not found")
        return report
    if is_cloud_only(path):
        report.problems.append(
            "cloud-only OneDrive placeholder; right-click it and choose 'Always keep on this device'"
        )
        return report

    size = path.stat().st_size
    if size == 0:
        report.problems.append("file is empty")
        return report
    if expected_size is not None and size != expected_size:
        report.problems.append(f"size {size} bytes differs from the source ({expected_size} bytes)")

    try:
        with zipfile.ZipFile(path) as archive:
            bad_member = archive.testzip()
            if bad_member:
                report.problems.append(f"corrupt archive member: {bad_member}")
            names = set(archive.namelist())
            for part in _REQUIRED_PARTS:
                if part not in names:
                    report.problems.append(f"missing part: {part}")
            if _DOCUMENT_PART in names:
                _check_document_xml(archive.read(_DOCUMENT_PART), report)
    except zipfile.BadZipFile:
        report.problems.append("not a valid DOCX: the ZIP archive is truncated or corrupt")

    return report


def _check_document_xml(data: bytes, report: IntegrityReport) -> None:
    if not data.rstrip().endswith(b"</w:document>"):
        report.problems.append(f"{_DOCUMENT_PART} is cut off (no closing </w:document>)")
        return
    try:
        etree.fromstring(data)
    except etree.XMLSyntaxError as exc:
        report.problems.append(f"{_DOCUMENT_PART} does not parse: {exc}")
