import io

import pytest
from typer.testing import CliRunner

from provenance.cli import app
from provenance.corpus import load_other_corpus
from provenance.pdf_io import PdfUnreadable, parse_pages, pdf_paragraphs


def make_pdf(path, pages):
    """A minimal text PDF: each page is a list of lines, drawn top to bottom in Helvetica."""
    objs = []

    def add(body: bytes) -> int:
        objs.append(body)
        return len(objs)

    add(b"<< /Type /Catalog /Pages 2 0 R >>")
    add(b"")  # pages tree, filled in below
    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for lines in pages:
        ops = ["BT /F1 10 Tf 12 TL 40 760 Td"]
        for ln in lines:
            safe = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({safe}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1", "replace")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        kids.append(add(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents {content} 0 R /Resources << /Font << /F1 {font} 0 R >> >> >>".encode()))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>".encode()
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n".encode() + body + b"\nendobj\n")
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(out.getvalue())
    return path


BODY = [
    "Risk management is the discipline of finding what could go wrong and decid-",
    "ing in advance what to do about it. Good programs combine clear ownership with",
    "honest measurement of exposure across the whole organization and its suppliers.",
    "Many firms underestimate how much depends on a few critical vendors.",
    "",
    "A second paragraph follows here and continues across several wrapped lines so that",
    "the reader can see how a single idea develops over more than one sentence in prose.",
    "It ends here.",
]


SECTORS = ["energy", "retail", "banking", "health", "transport", "software", "mining", "farming", "media", "telecom", "steel", "water"]


def page(n):
    """Running header and footer repeat on every page; the body text differs, as in a real report."""
    body = [ln.replace("suppliers.", f"suppliers in {SECTORS[n - 1]}.") for ln in BODY]
    return ["Risk Report 2018", *body, "https://example.org/some/link and www.example.org", "Year 2019 2020 2021 4,500 6,200 7,800 9,100", "1. INTRODUCTION TO THE REPORT", f"Page {n}"]


def test_cleans_headers_page_numbers_hyphens_links_tables_and_headings(tmp_path):
    path = make_pdf(tmp_path / "report.pdf", [page(n) for n in range(1, 7)])
    paras = pdf_paragraphs(path)
    text = "\n".join(paras)
    assert "Risk Report 2018" not in text and "Page 3" not in text  # running header and footer
    assert "ending in advance" not in text and "deciding in advance" in text  # hyphenated line end rejoined
    assert "example.org" not in text and "4,500" not in text and "INTRODUCTION" not in text
    first = [p for p in paras if p.startswith("Risk management")]
    assert len(first) == 6 and "honest measurement of exposure" in first[0] and "suppliers in energy" in first[0]
    assert all(len(p.split()) >= 6 for p in paras)


def test_page_range_limits_what_is_read(tmp_path):
    pages = [[f"Chapter {n} opens with a distinct sentence number {n}x that is long enough to keep as prose.", "A second line keeps the paragraph going for a little while longer here."] for n in range(1, 6)]
    path = make_pdf(tmp_path / "book.pdf", pages)
    text = " ".join(pdf_paragraphs(path, "2-3"))
    assert "number 2x" in text and "number 3x" in text and "number 1x" not in text and "number 4x" not in text
    assert list(parse_pages("2-3", 5)) == [1, 2] and list(parse_pages("4-", 5)) == [3, 4] and list(parse_pages(None, 3)) == [0, 1, 2]
    with pytest.raises(PdfUnreadable):
        parse_pages("two-three", 5)


def test_a_scanned_pdf_with_no_text_is_reported_not_guessed(tmp_path):
    path = make_pdf(tmp_path / "scan.pdf", [[], [], []])
    with pytest.raises(PdfUnreadable, match="OCR"):
        pdf_paragraphs(path)


def test_a_damaged_pdf_is_reported(tmp_path):
    bad = tmp_path / "bad.pdf"
    bad.write_bytes(b"%PDF-1.4 this is not really a pdf")
    with pytest.raises(PdfUnreadable):
        pdf_paragraphs(bad)


def test_pdfs_flow_through_the_other_people_loader_with_pages(tmp_path):
    folder = tmp_path / "other"
    folder.mkdir()
    make_pdf(folder / "report.pdf", [page(n) for n in range(1, 13)])
    make_pdf(folder / "scan.pdf", [[], []])
    (folder / "manifest.csv").write_text(
        "file,year,source,license,pages\nreport.pdf,2018,Agency,US government work,2-11\nscan.pdf,2017,Agency,US government work,\n",
        encoding="utf-8",
    )
    c = load_other_corpus(folder)
    assert {s.source_id for s in c.samples} == {"report.pdf"} and c.words > 150
    assert "cannot read" in dict(c.skipped)["scan.pdf"] and "OCR" in dict(c.skipped)["scan.pdf"]
    assert CliRunner().invoke(app, ["import-other", str(folder)]).exit_code == 0


def test_a_repeating_long_line_is_body_text_not_a_header(tmp_path):
    """The same long sentence at the top of every page must not be mistaken for a running header."""
    line = "This sentence is long enough and repeats on every page because the author reused it on purpose."
    pages = [["Short Header", line, f"Unique content for page {w} follows here and goes on for a while longer."] for w in "abcdef"]
    text = " ".join(pdf_paragraphs(make_pdf(tmp_path / "rep.pdf", pages)))
    assert text.count("reused it on purpose") == 6 and "Short Header" not in text


def test_a_long_running_header_with_no_punctuation_is_removed(tmp_path):
    """Eight words, no full stop: only the repeated-near-the-edge rule can tell this is page furniture."""
    header = "Managing Risk for Development World Development Report 2014 Overview"
    pages = [[header, f"Unique content for page {w} follows here and goes on for a while longer, with enough words.", "Another line of real prose continues the thought across the page for the reader."] for w in "abcdefgh"]
    text = " ".join(pdf_paragraphs(make_pdf(tmp_path / "hdr.pdf", pages)))
    assert "Managing Risk for Development" not in text and text.count("Unique content for page") == 8


def test_a_page_that_cannot_be_read_is_skipped_not_fatal():
    from provenance.pdf_io import _page_lines

    class Bad:
        def extract_text(self):
            raise ValueError("Reached maximum number of tokens per stream.")

    class Good:
        def extract_text(self):
            return " one \n\n two "

    assert _page_lines(Bad()) == []
    assert _page_lines(Good()) == ["one", "", "two"]


def test_list_and_reference_paragraphs_are_not_prose():
    from provenance.pdf_io import _list_or_reference as f

    assert f("• How does the entity determine the necessary skills and experience needed to design the system?")
    assert f("———. 2013. Beyond the Annual Budget: Global Experience with Frameworks. Washington, DC: World Bank.")
    assert f("Smith, J. 2006. Public Choice. Oxford: OUP. Jones, K. 2007. Why Cooperate. New York: Oxford 2007.")
    assert not f("The committee met in 2019 and decided that the budget should be reviewed again before the end of the year.")


def test_pdf_paragraphs_are_cached(tmp_path, monkeypatch):
    import provenance.pdf_io as pio

    f = tmp_path / "x.pdf"
    f.write_bytes(b"not a real pdf")
    calls = []
    monkeypatch.setattr(pio, "_extract_paragraphs", lambda p, pages=None: calls.append(1) or ["one two three four five six seven"])
    assert pio.pdf_paragraphs(f) == pio.pdf_paragraphs(f) and len(calls) == 1
    f.write_bytes(b"changed file contents")
    pio.pdf_paragraphs(f)
    assert len(calls) == 2
