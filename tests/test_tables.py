"""Short grid-table cells are scored as separate, untested passages; the prose results do not change."""

from docx import Document
from typer.testing import CliRunner

import provenance.calibrate as cal_mod
from conftest import words
from provenance.cli import app
from provenance.docx_io import load
from provenance.remediate import (
    build_flags, build_uncertain, comment_text, disclosure_markdown, html_report, new_ledger, rescan_ledger,
    unresolved, write_commented_copy,
)
from provenance.scan import run_scan
from provenance.segment import SegmentConfig, segment
from provenance.signals.lexicon import load_lexicon
from test_remediate import FakeScorer, StubModel

import pytest

CFG = dict(window_words=300, min_window_words=150)


def _grid(d, rows, cols=2, cell_words=10, tag="cell"):
    t = d.add_table(rows=rows, cols=cols)
    for r in range(rows):
        for c in range(cols):
            t.cell(r, c).text = words(cell_words, f"{tag}{r}x{c}y")
    return t


@pytest.fixture
def tables_docx(tmp_path):
    d = Document()
    d.add_heading("Chapter 1: Prose and a table", 1)
    d.add_paragraph(words(320, "prose"))
    t = _grid(d, rows=12)  # row 0 is the header; 11 rows x 2 cells, less 4 special ones, = 180 words
    t.cell(1, 0).text = "Key term"  # label
    t.cell(2, 0).text = "See notes https://example.com/a/very/long/path"  # only two words besides the URL
    t.cell(2, 1).text = "Source https://example.com/x www.example.org/y"
    t.cell(3, 0).text = words(25, "long")  # long enough to be prose
    d.add_heading("Chapter 2: Only a table", 1)
    _grid(d, rows=1, cols=16, tag="solo")  # one row, so it is not a header: 160 words
    d.add_heading("Chapter 3: A little table", 1)
    d.add_paragraph(words(310, "more"))
    _grid(d, rows=3, tag="tiny")  # 40 words after the header row
    d.add_heading("Sources", 1)
    _grid(d, rows=12, tag="cited")
    path = tmp_path / "tables.docx"
    d.save(path)
    return path


def _texts(parsed, windows):
    by_index = {b.index: b for b in parsed.blocks if b.part == "body"}
    return [by_index[i].text for w in windows for i in w.block_indexes]


def test_table_passages_leave_prose_segmentation_unchanged(tables_docx):
    parsed = load(tables_docx)
    off = segment(parsed, SegmentConfig(**CFG))
    on = segment(parsed, SegmentConfig(**CFG, table_passages=True))
    assert off.table_windows == []
    assert [(w.id, w.block_indexes) for w in on.windows] == [(w.id, w.block_indexes) for w in off.windows]
    assert on.excluded == off.excluded and on.scored_words == off.scored_words
    assert [w.id for w in on.table_windows] == [len(on.windows) + n for n in range(len(on.table_windows))]
    prose = {i for w in on.windows for i in w.block_indexes}
    assert not prose & {i for w in on.table_windows for i in w.block_indexes}  # no paragraph is scored twice


def test_which_cells_make_a_table_passage(tables_docx):
    parsed = load(tables_docx)
    s = segment(parsed, SegmentConfig(**CFG, table_passages=True))
    got = {w.section_title: w for w in s.table_windows}
    assert set(got) == {"Chapter 1: Prose and a table", "Chapter 2: Only a table", "Chapter 3: A little table"}
    first = _texts(parsed, [got["Chapter 1: Prose and a table"]])
    assert not any(t.startswith(("cell0x", "long", "Key term", "Source ")) for t in first)  # header, long, label, URLs
    assert "See notes https://example.com/a/very/long/path" not in first
    assert not got["Chapter 1: Prose and a table"].insufficient
    assert got["Chapter 2: Only a table"].words == 160 and not got["Chapter 2: Only a table"].insufficient
    assert got["Chapter 3: A little table"].words == 40 and got["Chapter 3: A little table"].insufficient


def test_no_tables_means_no_table_windows(tmp_path):
    d = Document()
    d.add_heading("Chapter 1", 1)
    d.add_paragraph(words(320, "p"))
    d.save(tmp_path / "plain.docx")
    report = run_scan(tmp_path / "plain.docx", scorer=FakeScorer(), model=StubModel(load_lexicon().version),
                      config=SegmentConfig(**CFG, table_passages=True))
    assert report.tables == [] and report.meta["tables"]["windows"] == 0
    ledger = new_ledger(report, [], "balanced")
    assert "Tables (untested)" not in html_report(report, ledger, {}, tmp_path / "p.html").read_text(encoding="utf-8")


def _scan(path, tables=True):
    model = StubModel(load_lexicon().version)
    report = run_scan(path, scorer=FakeScorer(), model=model, config=SegmentConfig(**CFG, table_passages=tables))
    return model, report, load(path)


def test_scan_scores_tables_apart_and_prose_results_are_identical(tables_docx):
    _, off, _ = _scan(tables_docx, tables=False)
    _, on, _ = _scan(tables_docx)
    assert on.windows == off.windows
    assert on.meta["calibration"] == off.meta["calibration"]
    assert on.meta["words_scored"] == off.meta["words_scored"] and on.meta["windows"] == off.meta["windows"]
    assert off.tables == [] and "tables" not in off.meta
    scored = [r for r in on.tables if not r["insufficient"]]
    assert len(scored) == 2 and all(r["score"]["flagged"] for r in scored)
    assert on.meta["tables"] == {
        "windows": 3, "windows_scored": 2, "words_scored": sum(r["words"] for r in scored),
        "windows_flagged": 2, "words_flagged": sum(r["words"] for r in scored),
    }


def _ledger_with_table_flags(path):
    model, report, parsed = _scan(path)
    flags = build_flags(report, parsed, "balanced")
    tflags = build_flags(report, parsed, "balanced", table=True)
    ledger = new_ledger(report, flags, "balanced", table_flags=tflags)
    return model, report, flags, tflags, ledger


def test_table_flags_get_their_own_comment_and_replies_are_honoured(tables_docx, tmp_path):
    model, report, flags, tflags, ledger = _ledger_with_table_flags(tables_docx)
    assert [f["id"] for f in tflags] == ["T-001", "T-002"] and all(f["table"] for f in tflags)
    assert all(f["id"].startswith("P-") for f in flags) and ledger["flags"] == flags
    assert comment_text(tflags[0]).startswith("Table (untested): Provenance T-001")
    assert [f["id"] for f in unresolved(ledger)] == [f["id"] for f in flags]  # untested flags do not block

    out = tmp_path / "t.reviewed.docx"
    write_commented_copy(tables_docx, flags + tflags, out)
    reviewed = load(out)
    assert len(list(reviewed.document.comments)) == len(flags) + len(tflags)
    ours = next(c for c in reviewed.document.comments if "T-001" in c.text)
    ours.add_paragraph("AI-ASSISTED")  # the author types into our comment
    reviewed.document.save(str(out))
    counts = rescan_ledger(out, ledger, None)
    assert ledger["table_flags"][0]["status"] == "disclosed" and ledger["table_flags"][1]["status"] == "open"
    assert counts.get("edited_unscored", 0) == 0
    text = disclosure_markdown(ledger, out.name, "abc")
    assert "T-001" in text and "untested" in text and "Portions of this manuscript" in text


def test_edited_table_passage_is_rescored(tables_docx, tmp_path, monkeypatch):
    model, report, flags, tflags, ledger = _ledger_with_table_flags(tables_docx)
    out = tmp_path / "t.reviewed.docx"
    write_commented_copy(tables_docx, flags + tflags, out)
    d = Document(str(out))
    cell = next(p for t in d.tables for row in t.rows for c in row.cells for p in c.paragraphs if p.text.startswith("solo0x1y"))
    cell.runs[0].text = "A cell I rewrote in my own words today."
    for r in cell.runs[1:]:
        r.text = ""
    d.save(str(out))
    monkeypatch.setattr(cal_mod, "extract_features", lambda text, scorer, lex: {})
    model.probability = lambda feats: 0.1
    counts = rescan_ledger(out, ledger, model)
    assert counts["rescored"] == 1
    assert {f["id"]: f["status"] for f in ledger["table_flags"]} == {"T-001": "open", "T-002": "resolved"}


def test_html_lists_tables_apart(tables_docx, tmp_path):
    model, report, parsed = _scan(tables_docx)
    tflags = build_flags(report, parsed, "balanced", table=True)
    for r in report.tables:
        if r.get("score"):
            r["score"].update({"flagged": False, "label": "uncertain"})
    unc = build_uncertain(report, parsed, table=True)
    assert [u["id"] for u in unc] == ["TU-001", "TU-002"]
    ledger = new_ledger(report, [], "balanced", table_flags=tflags, table_uncertain=unc)
    h = html_report(report, ledger, {}, tmp_path / "h.html").read_text(encoding="utf-8")
    assert "Tables (untested)" in h and "T-001" in h and "TU-001" in h


def test_ledger_from_before_tables_still_works(tables_docx, tmp_path):
    model, report, parsed = _scan(tables_docx, tables=False)
    flags = build_flags(report, parsed, "balanced")
    ledger = new_ledger(report, flags, "balanced")
    for key in ("table_flags", "table_uncertain"):
        ledger.pop(key, None)
    out = tmp_path / "o.reviewed.docx"
    write_commented_copy(tables_docx, flags, out)
    rescan_ledger(out, ledger, None)
    assert "untested" not in disclosure_markdown(ledger, out.name, "abc")
    assert "Tables (untested)" not in html_report(report, ledger, {}, tmp_path / "o.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("extra, expected", [([], True), (["--no-tables"], False)])
def test_cli_tables_are_on_by_default_and_can_be_turned_off(tables_docx, tmp_path, monkeypatch, extra, expected):
    model = StubModel(load_lexicon().version)
    model.window_words = 300
    monkeypatch.setattr(cal_mod.CalibratedModel, "load", classmethod(lambda cls, p: model))
    cal_file = tmp_path / "model.json"
    cal_file.write_text("{}")
    out = tmp_path / "out"
    runner = CliRunner()
    res = runner.invoke(app, ["scan", str(tables_docx), "--no-model", "--calibration", str(cal_file), "--out", str(out), *extra])
    assert res.exit_code == 0, res.output
    assert ("Tables (untested)" in res.output) is expected
    comments = [c.text for c in load(out / "tables.reviewed.docx").document.comments]
    assert any(c.startswith("Table (untested)") for c in comments) is expected
    res = runner.invoke(app, ["rescan", str(out / "tables.reviewed.docx"), "--calibration", str(cal_file), "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert ("Table passages (untested)" in res.output) is expected
    res = runner.invoke(app, ["check-ready", str(out / "tables.reviewed.docx"), "--out", str(out)])
    assert res.exit_code == 1  # the prose flags are still open
    assert ("do not block" in " ".join(res.output.split())) is expected
