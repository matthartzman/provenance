"""Test fixtures: a small DOCX that exercises every parsing rule."""

import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE
from docx.oxml import parse_xml

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
W14 = "http://schemas.microsoft.com/office/word/2010/wordml"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
NS = f'xmlns:w="{W}" xmlns:mc="{MC}"'


def _inject(paragraph, xml: str) -> None:
    """Append raw WordprocessingML (several siblings allowed) to a paragraph."""
    wrapper = parse_xml(f"<w:wrap {NS}>{xml}</w:wrap>")
    for child in list(wrapper):
        paragraph._p.append(child)


def _add_footnotes(path: Path) -> None:
    """Add a footnotes part (python-docx cannot create one)."""
    footnotes = (
        f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:footnotes xmlns:w="{W}">'
        f'<w:footnote w:type="separator" w:id="-1"><w:p><w:r><w:separator/></w:r></w:p></w:footnote>'
        f'<w:footnote w:id="1"><w:p><w:r><w:t>Footnote one text</w:t></w:r></w:p></w:footnote>'
        f"</w:footnotes>"
    )
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            data = src.read(item.filename)
            if item.filename == "[Content_Types].xml":
                data = data.replace(
                    b"</Types>",
                    b'<Override PartName="/word/footnotes.xml" ContentType="application/vnd.openxmlformats-'
                    b'officedocument.wordprocessingml.footnotes+xml"/></Types>',
                )
            if item.filename == "word/_rels/document.xml.rels":
                data = data.replace(
                    b"</Relationships>",
                    b'<Relationship Id="rIdFn1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                    b'relationships/footnotes" Target="footnotes.xml"/></Relationships>',
                )
            dst.writestr(item, data)
        dst.writestr("word/footnotes.xml", footnotes)
    tmp.replace(path)


@pytest.fixture
def sample_docx(tmp_path: Path) -> Path:
    d = Document()
    d.styles.add_style("toc 1", WD_STYLE_TYPE.PARAGRAPH)

    d.add_heading("Chapter One", 1)
    p = d.add_paragraph("Plain paragraph with several words in it.")
    p._p.set(f"{{{W14}}}paraId", "1A2B3C4D")

    # tracked insert counts, tracked delete and hidden text do not, hyperlink text counts
    p = d.add_paragraph()
    _inject(
        p,
        '<w:r><w:t xml:space="preserve">Kept </w:t></w:r>'
        '<w:ins w:id="1" w:author="a"><w:r><w:t xml:space="preserve">inserted </w:t></w:r></w:ins>'
        '<w:del w:id="2" w:author="a"><w:r><w:delText xml:space="preserve">deleted </w:delText></w:r></w:del>'
        '<w:r><w:rPr><w:vanish/></w:rPr><w:t xml:space="preserve">hidden </w:t></w:r>'
        '<w:hyperlink w:anchor="x"><w:r><w:t>linked</w:t></w:r></w:hyperlink>',
    )

    # tab, soft line break, page break (adds nothing)
    p = d.add_paragraph()
    _inject(p, '<w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c</w:t><w:br w:type="page"/><w:t>d</w:t></w:r>')

    # complex field: the code is skipped, the result is kept
    p = d.add_paragraph()
    _inject(
        p,
        '<w:r><w:t xml:space="preserve">Page </w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> PAGE </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        '<w:r><w:t>7</w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r>',
    )

    d.add_paragraph("Contents line", style="toc 1")

    # a table with a nested table
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text = "alpha beta"
    t.cell(0, 1).text = "cell right"
    nested = t.cell(1, 0).add_table(rows=1, cols=2)
    nested.cell(0, 0).text = "nested gamma"
    nested.cell(0, 1).text = "nested delta"
    t.cell(1, 1).text = "last cell"

    # a text box (live branch plus the fallback copy that must not be counted twice)
    host = d.add_paragraph()
    box = '<w:r><w:pict><w:txbxContent><w:p><w:r><w:t>boxed</w:t></w:r></w:p></w:txbxContent></w:pict></w:r>'
    _inject(
        host,
        '<w:r><w:t xml:space="preserve">Host text </w:t></w:r>'
        f'<mc:AlternateContent><mc:Choice Requires="wps">{box}</mc:Choice><mc:Fallback>{box}</mc:Fallback></mc:AlternateContent>',
    )

    d.add_heading("Section", 2)
    d.add_paragraph("")
    d.add_paragraph("Final paragraph text here.")

    path = tmp_path / "sample.docx"
    d.save(path)
    _add_footnotes(path)
    return path


def words(n: int, tag: str = "w") -> str:
    """n distinct words ending in a full stop, so it is exactly one sentence."""
    return " ".join(f"{tag}{i}" for i in range(n)) + "."


@pytest.fixture
def book_docx(tmp_path: Path) -> Path:
    """A miniature book with every segmentation case: boilerplate, TOC, parts, chapters,
    label, quotations, callout box, grid table, bullets, a short chapter and a Sources section."""
    d = Document()
    d.styles.add_style("toc 1", WD_STYLE_TYPE.PARAGRAPH)

    d.add_heading("© Copyright 2026 Example LLC", 2)
    d.add_paragraph(words(10, "legal"))
    d.add_heading("Table of Contents", 2)
    d.add_paragraph("Chapter 1\t3", style="toc 1")
    d.add_paragraph("Chapter 2\t9", style="toc 1")
    d.add_heading("PART I: \nThe System", 1)
    d.add_paragraph(words(60, "intro"))

    d.add_heading("Chapter 1: Start", 2)
    d.add_paragraph(words(80, "a"))
    d.add_paragraph("Key point")  # label: two words
    d.add_paragraph(words(70, "b"))
    d.add_paragraph("“" + " ".join(f"q{i}" for i in range(10)) + "”")  # wrapped in quotation marks
    d.add_paragraph(words(10, "sq"), style="Quote")  # quotation by style
    d.add_paragraph(words(90, "c"))
    d.add_paragraph("• " + " ".join(f"bullet{i}" for i in range(11)) + ".")  # 12 words
    callout = d.add_table(rows=1, cols=1)
    callout.cell(0, 0).text = words(40, "box")
    grid = d.add_table(rows=2, cols=2)
    grid.cell(0, 0).text = words(10, "short")  # too short to count as prose
    grid.cell(0, 1).text = words(25, "long")  # long enough

    d.add_heading("Chapter 2: Short", 2)
    d.add_paragraph(words(40, "tiny"))

    d.add_heading("Appendices", 1)
    d.add_heading("Sources", 2)
    d.add_paragraph(words(30, "cite"))

    path = tmp_path / "book.docx"
    d.save(path)
    return path


@pytest.fixture(autouse=True)
def _mail_index_in_tmp(tmp_path_factory, monkeypatch):
    """Keep the mail index out of the real home folder."""
    from provenance import mail

    monkeypatch.setattr(mail, "INDEX_DIR", tmp_path_factory.mktemp("mail-index"))
    mail._SCAN_CACHE.clear()
