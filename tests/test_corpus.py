from docx import Document
from typer.testing import CliRunner

from conftest import words
from provenance.cli import app
from provenance.corpus import load_other_corpus


def prose(n_paragraphs: int, tag: str) -> str:
    return "\n\n".join(words(60, f"{tag}{i}x") for i in range(n_paragraphs))


def make_folder(tmp_path):
    f = tmp_path / "other"
    f.mkdir()
    (f / "good.txt").write_text(prose(5, "good"), encoding="utf-8")
    (f / "late.txt").write_text(prose(5, "late"), encoding="utf-8")
    (f / "undated.txt").write_text(prose(5, "und"), encoding="utf-8")
    (f / "nolicense.txt").write_text(prose(5, "nol"), encoding="utf-8")
    (f / "short.txt").write_text(words(40, "sh"), encoding="utf-8")
    (f / "image.png").write_bytes(b"x")
    (f / "stray.txt").write_text(prose(5, "stray"), encoding="utf-8")
    d = Document()
    for i in range(4):
        d.add_paragraph(words(60, f"doc{i}x"))
    d.save(f / "report.docx")
    (f / "bad.docx").write_bytes(b"not a zip")
    (f / "manifest.csv").write_text(
        "file,year,source,license\n"
        "good.txt,2018,Example Press,public domain\n"
        "late.txt,2023,Example,CC-BY\n"
        "undated.txt,,Example,CC-BY\n"
        "nolicense.txt,2019,Example,\n"
        "short.txt,2015,Example,CC-BY\n"
        "image.png,2015,Example,CC-BY\n"
        "report.docx,2017,Agency,US government work\n"
        "bad.docx,2017,Agency,US government work\n"
        "missing.txt,2017,Example,CC-BY\n",
        encoding="utf-8",
    )
    return f


def test_only_dated_licensed_pre_2022_text_is_used(tmp_path):
    c = load_other_corpus(make_folder(tmp_path))
    assert {s.source_id for s in c.samples} == {"good.txt", "report.docx"}
    assert all(s.stratum == "E" and s.year <= 2021 and s.words >= 150 for s in c.samples)
    reasons = dict(c.skipped)
    assert "after 2021" in reasons["late.txt"] and "AI help" in reasons["late.txt"]
    assert "year missing" in reasons["undated.txt"]
    assert "license missing" in reasons["nolicense.txt"]
    assert "fewer than 150" in reasons["short.txt"]
    assert "unsupported" in reasons["image.png"]
    assert "cannot read" in reasons["bad.docx"]
    assert reasons["missing.txt"] == "file not found"
    assert c.unlisted == ["stray.txt"]


def test_the_year_limit_is_adjustable(tmp_path):
    c = load_other_corpus(make_folder(tmp_path), max_year=2023)
    assert "late.txt" in {s.source_id for s in c.samples}


def test_missing_manifest_is_reported(tmp_path):
    c = load_other_corpus(tmp_path)
    assert not c.samples and "manifest.csv" in c.skipped[0][1]


def test_cli_import_other(tmp_path):
    runner = CliRunner()
    res = runner.invoke(app, ["import-other", str(make_folder(tmp_path))])
    assert res.exit_code == 0, res.output
    assert "never used for your style baseline" in res.output.replace("\n", " ")
    assert runner.invoke(app, ["import-other", str(tmp_path / "empty")]).exit_code == 1


def test_short_headed_sections_are_pooled_for_calibration(tmp_path):
    """Five 60-word sections used to give nothing, because each was under 150 words on its own."""
    from provenance.corpus import load_own_docx

    d = Document()
    for i in range(5):
        d.add_heading(f"Goal {i}", 2)
        d.add_paragraph(words(60, f"sec{i}x"))
    path = tmp_path / "goals.docx"
    d.save(path)
    samples = load_own_docx(path)
    assert samples and sum(s.words for s in samples) == 300
    assert all(s.stratum == "D" for s in samples)
    text = " ".join(s.text for s in samples)
    assert "sec0x0" in text and "sec4x59" in text and "Goal 0" not in text  # headings stay out
    # the manuscript scan is unchanged: each short section is still reported as too short to score
    from provenance.docx_io import load
    from provenance.segment import segment

    assert all(w.insufficient for w in segment(load(path)).windows)
