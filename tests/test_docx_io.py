import os
import shutil
import zipfile
from pathlib import Path

import pytest

from provenance.docx_io import Annotation, DocxIntegrityError, annotate, load, paragraph_text
from provenance.roundtrip import (
    _compare_other_parts,
    _normalized_document_xml,
    verify_roundtrip,
)


def block(parsed, startswith):
    matches = [b for b in parsed.blocks if b.text.startswith(startswith)]
    assert len(matches) == 1, f"{startswith!r} matched {len(matches)} blocks"
    return matches[0]


def test_text_rules(sample_docx):
    parsed = load(sample_docx)
    assert block(parsed, "Kept").text == "Kept inserted linked"  # insert kept; delete and hidden dropped
    assert block(parsed, "a\t").text == "a\tb\ncd"  # tab, soft break kept; page break adds nothing
    assert block(parsed, "Page").text == "Page 7"  # field code skipped, result kept


def test_blocks_follow_document_order_with_table_context(sample_docx):
    parsed = load(sample_docx)
    texts = [b.text for b in parsed.blocks if b.part == "body" and b.text.strip()]
    assert texts.index("alpha beta") < texts.index("cell right") < texts.index("nested gamma")
    assert texts.index("nested delta") < texts.index("last cell") < texts.index("Host text ")

    assert block(parsed, "alpha beta").table.depth == 0
    gamma, delta = block(parsed, "nested gamma"), block(parsed, "nested delta")
    assert gamma.table.depth == 1 and gamma.kind == "table"
    assert gamma.table.table_index != block(parsed, "alpha beta").table.table_index
    assert (gamma.table.row, gamma.table.col) == (0, 0) and (delta.table.row, delta.table.col) == (0, 1)
    assert block(parsed, "Plain").table is None


def test_textbox_paragraph_is_emitted_once(sample_docx):
    parsed = load(sample_docx)
    assert [b.text for b in parsed.blocks if b.kind == "textbox"] == ["boxed"]
    assert block(parsed, "Host text").text == "Host text "  # box text is not part of the host paragraph


def test_headings_toc_and_paragraph_ids(sample_docx):
    parsed = load(sample_docx)
    assert [(b.heading_level, b.text) for b in parsed.headings()] == [(1, "Chapter One"), (2, "Section")]
    assert block(parsed, "Contents line").is_toc
    assert block(parsed, "Plain").para_id == "1A2B3C4D"
    assert block(parsed, "Plain").anchor == "1A2B3C4D"
    assert block(parsed, "Final").anchor == f"body:{block(parsed, 'Final').index}"  # fallback anchor


def test_footnotes_are_parsed_separately(sample_docx):
    parsed = load(sample_docx)
    notes = [b for b in parsed.blocks if b.kind == "footnote"]
    assert [(b.part, b.note_id, b.text) for b in notes] == [("footnotes", "1", "Footnote one text")]
    assert all(b.part == "body" for b in parsed.blocks if b.kind != "footnote")


def test_stats_counts(sample_docx):
    st = load(sample_docx).stats()
    assert st["tables"] == 2 and st["headings"] == 2 and st["toc_paragraphs"] == 1
    assert st["by_kind"]["footnote"]["words"] == 3


def test_load_rejects_truncated_file(sample_docx, tmp_path):
    cut = tmp_path / "cut.docx"
    cut.write_bytes(sample_docx.read_bytes()[:300])
    with pytest.raises(DocxIntegrityError):
        load(cut)


def test_roundtrip_passes_on_every_paragraph(sample_docx):
    body_with_text = [b for b in load(sample_docx).blocks if b.part == "body" and b.word_count]
    result = verify_roundtrip(sample_docx, sample=1000)
    assert result.ok, result.problems
    assert result.annotated == len(body_with_text)
    assert result.paragraphs == len([b for b in load(sample_docx).blocks if b.part == "body"])


def test_annotate_adds_comment_and_highlight_without_touching_source(sample_docx, tmp_path):
    before = sample_docx.read_bytes()
    parsed = load(sample_docx)
    target = block(parsed, "Kept")
    out = tmp_path / "out.reviewed.docx"
    res = annotate(parsed, [(target, Annotation("First line\nSecond line"))], out)
    assert res.applied == [target.index] and not res.skipped
    assert sample_docx.read_bytes() == before

    with zipfile.ZipFile(out) as z:
        comments = z.read("word/comments.xml").decode()
        doc = z.read("word/document.xml").decode()
    assert "First line" in comments and "Second line" in comments
    assert doc.count("commentRangeStart") == 1 and "w:highlight" in doc
    assert [b.text for b in load(out).blocks if b.text.startswith("Kept")] == ["Kept inserted linked"]


def test_annotate_refuses_to_overwrite(sample_docx, tmp_path):
    parsed = load(sample_docx)
    target = block(parsed, "Plain")
    with pytest.raises(ValueError):
        annotate(parsed, [(target, Annotation("x"))], sample_docx, overwrite=True)  # the source itself
    existing = tmp_path / "exists.docx"
    existing.write_bytes(b"keep me")
    with pytest.raises(FileExistsError):
        annotate(load(sample_docx), [(target, Annotation("x"))], existing)
    assert existing.read_bytes() == b"keep me"


def test_annotate_skips_footnotes_and_empty_paragraphs(sample_docx, tmp_path):
    parsed = load(sample_docx)
    footnote = next(b for b in parsed.blocks if b.kind == "footnote")
    empty = next(b for b in parsed.blocks if b.part == "body" and not b.text.strip())
    res = annotate(parsed, [(footnote, Annotation("x")), (empty, Annotation("y"))], tmp_path / "o.docx")
    assert res.applied == [] and len(res.skipped) == 2


def test_paragraph_text_ignores_non_string_nodes():
    from docx.oxml import parse_xml

    p = parse_xml(
        '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<!-- note --><w:r><w:t>ok</w:t></w:r></w:p>"
    )
    assert paragraph_text(p) == "ok"


# --- the checker itself must be able to fail ------------------------------------------


def _rewrite(src: Path, dst: Path, name: str, transform) -> None:
    with zipfile.ZipFile(src) as a, zipfile.ZipFile(dst, "w") as b:
        for item in a.infolist():
            data = a.read(item.filename)
            b.writestr(item, transform(data) if item.filename == name else data)


def test_checker_detects_changed_paragraph_text(sample_docx, tmp_path):
    tampered = tmp_path / "tampered.docx"
    _rewrite(sample_docx, tampered, "word/document.xml", lambda d: d.replace(b"Final paragraph", b"Final paragraPH"))
    assert _normalized_document_xml(sample_docx) != _normalized_document_xml(tampered)


def test_checker_detects_changed_or_missing_other_parts(sample_docx, tmp_path):
    changed = tmp_path / "changed.docx"
    _rewrite(sample_docx, changed, "word/footnotes.xml", lambda d: d.replace(b"Footnote one", b"Footnote two"))
    problems: list[str] = []
    _compare_other_parts(sample_docx, changed, problems)
    assert any("word/footnotes.xml" in p for p in problems)

    missing = tmp_path / "missing.docx"
    with zipfile.ZipFile(sample_docx) as a, zipfile.ZipFile(missing, "w") as b:
        for item in a.infolist():
            if item.filename != "word/footnotes.xml":
                b.writestr(item, a.read(item.filename))
    problems = []
    _compare_other_parts(sample_docx, missing, problems)
    assert any("missing" in p for p in problems)


# --- the real manuscript (opt-in: set PROVENANCE_MANUSCRIPT to its path) -----------------

MANUSCRIPT = os.environ.get("PROVENANCE_MANUSCRIPT")


@pytest.mark.skipif(not MANUSCRIPT, reason="set PROVENANCE_MANUSCRIPT to run against the real manuscript")
def test_real_manuscript_roundtrip(tmp_path):
    copy = tmp_path / "manuscript.docx"
    shutil.copy(MANUSCRIPT, copy)
    result = verify_roundtrip(copy, sample=50, seed=1)
    assert result.ok, result.problems
    assert result.paragraphs > 1000


def test_inspect_around_shows_structure_without_text(sample_docx):
    from typer.testing import CliRunner

    from provenance.cli import app

    res = CliRunner().invoke(app, ["inspect", str(sample_docx), "--around", "Chapter One"])
    assert res.exit_code == 0 and "Heading at position" in res.output and "Words" in res.output
    assert "Plain paragraph with several words" not in res.output  # body text is never printed
    assert "No heading contains" in CliRunner().invoke(app, ["inspect", str(sample_docx), "--around", "zzz"]).output


def test_long_heading_styled_paragraph_is_treated_as_prose(tmp_path):
    from docx import Document

    from provenance.docx_io import load

    d = Document()
    d.add_heading("A real heading", 1)
    d.add_paragraph("word " * 60, style="Heading 1")  # Word gives pasted prose the heading style
    d.add_paragraph("Another ordinary paragraph of prose.")
    path = tmp_path / "h.docx"
    d.save(path)
    blocks = load(path).blocks
    assert [b.heading_level for b in blocks] == [1, None, None]
    assert [h.text for h in load(path).headings()] == ["A real heading"]
