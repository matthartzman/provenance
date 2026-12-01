import pytest
from docx import Document
from docx.enum.style import WD_STYLE_TYPE

from conftest import words
from provenance.corpus import load_own_docx
from provenance.docx_io import italic_text, load
from provenance.inventory import build_inventory


def mixed_docx(tmp_path):
    d = Document()
    emph = d.styles.add_style("MyEmphasis", WD_STYLE_TYPE.CHARACTER)
    emph.font.italic = True
    quote = d.styles.add_style("SlantedPara", WD_STYLE_TYPE.PARAGRAPH)
    quote.font.italic = True

    p = d.add_paragraph()  # mixed: only the middle run is italic
    p.add_run("Template text that is not mine. ")
    p.add_run("My own sentence in italics here.").italic = True
    p.add_run(" More template text.")

    p = d.add_paragraph()  # italic by character style, with a plain run in between
    p.add_run("Styled italic words ", style="MyEmphasis")
    p.add_run("plain bit ")
    p.add_run("second italic stretch.", style="MyEmphasis")

    d.add_paragraph("Whole paragraph italic by its style.", style="SlantedPara")
    p = d.add_paragraph()  # explicit italic OFF overrides the paragraph style
    p.style = "SlantedPara"
    r = p.add_run("Switched off italic words.")
    r.italic = False
    d.add_paragraph("Plain paragraph that is not mine at all.")
    path = tmp_path / "mixed.docx"
    d.save(path)
    return path


def test_italic_text_by_direct_style_and_paragraph_formatting(tmp_path):
    parsed = load(mixed_docx(tmp_path))
    got = [italic_text(parsed, b) for b in parsed.blocks]
    assert got[0] == "My own sentence in italics here."
    assert got[1] == "Styled italic words second italic stretch."
    assert got[2] == "Whole paragraph italic by its style."
    assert got[3] == ""  # italic explicitly switched off
    assert got[4] == ""


def test_only_italics_excludes_everything_else(tmp_path):
    path = tmp_path / "long.docx"
    d = Document()
    for i in range(12):
        p = d.add_paragraph()
        p.add_run(words(30, f"notmine{i}x") + " ")
        p.add_run(words(30, f"mine{i}x")).italic = True
    d.save(path)

    samples = load_own_docx(path, only="italics", window_words=150)
    text = " ".join(s.text for s in samples)
    assert samples and "mine0x0" in text and "notmine" not in text
    assert sum(s.words for s in samples) == 12 * 30
    assert all(s.stratum == "D" for s in samples)
    with pytest.raises(ValueError):
        load_own_docx(path, only="bold")


def test_only_italics_reports_nothing_when_there_is_too_little(tmp_path):
    assert load_own_docx(mixed_docx(tmp_path), only="italics") == []


def test_inventory_shows_italic_words(tmp_path):
    mixed_docx(tmp_path)
    (row,) = build_inventory(tmp_path, before="2100-01-01").rows
    assert row.italic_words == 6 + 6 + 6  # per the three italic paragraphs in the fixture
