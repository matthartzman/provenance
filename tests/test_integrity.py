import zipfile
from pathlib import Path

import docx
import pytest

from provenance.integrity import check_docx


@pytest.fixture
def good_docx(tmp_path: Path) -> Path:
    path = tmp_path / "good.docx"
    document = docx.Document()
    for i in range(50):
        document.add_paragraph(f"Paragraph {i} of a sample manuscript.")
    document.save(path)
    return path


def test_good_docx_passes(good_docx: Path) -> None:
    assert check_docx(good_docx).ok


def test_missing_file_fails(tmp_path: Path) -> None:
    assert check_docx(tmp_path / "nope.docx").problems == ["file not found"]


def test_empty_file_fails(tmp_path: Path) -> None:
    empty = tmp_path / "empty.docx"
    empty.write_bytes(b"")
    assert check_docx(empty).problems == ["file is empty"]


def test_truncated_archive_fails(good_docx: Path, tmp_path: Path) -> None:
    data = good_docx.read_bytes()
    cut = tmp_path / "cut.docx"
    cut.write_bytes(data[: len(data) // 2])
    report = check_docx(cut)
    assert not report.ok
    assert "truncated or corrupt" in report.problems[0]


def test_size_mismatch_fails(good_docx: Path) -> None:
    size = good_docx.stat().st_size
    report = check_docx(good_docx, expected_size=size + 1)
    assert any("differs from the source" in p for p in report.problems)


def test_cut_document_xml_fails(good_docx: Path, tmp_path: Path) -> None:
    rebuilt = tmp_path / "cut-xml.docx"
    with zipfile.ZipFile(good_docx) as src, zipfile.ZipFile(rebuilt, "w") as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "word/document.xml":
                data = data[: len(data) * 2 // 3]
            dst.writestr(item, data)
    report = check_docx(rebuilt)
    assert any("cut off" in p for p in report.problems)
