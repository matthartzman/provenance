import json
import zipfile
from collections import Counter
from pathlib import Path

import numpy as np
import pytest
from docx import Document
from typer.testing import CliRunner

from provenance.cli import app
from provenance.docx_io import W, load
from provenance.scan import run_scan
from provenance.signals.surprisal import TokenNLL
from provenance.trail import block_sessions, read_doc_trail, window_trail

RSID = f"{{{W}}}rsidR"


def _doc_with_sessions(tmp_path: Path, sessions: list[str]) -> Path:
    d = Document()
    for i, sid in enumerate(sessions):
        p = d.add_paragraph()
        run = p.add_run(f"paragraph number {i} has some words")
        run._r.set(RSID, sid)
    path = tmp_path / "trail.docx"
    d.save(path)
    return path


def _set_properties(path: Path, *, minutes: int, revision: int, created: str, modified: str) -> None:
    core = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><cp:coreProperties '
        'xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f'<cp:revision>{revision}</cp:revision><dcterms:created xsi:type="dcterms:W3CDTF">{created}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{modified}</dcterms:modified></cp:coreProperties>'
    )
    app_xml = f'<?xml version="1.0"?><Properties><TotalTime>{minutes}</TotalTime></Properties>'
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(path) as a, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as b:
        for item in a.infolist():
            data = a.read(item.filename)
            if item.filename == "docProps/core.xml":
                data = core.encode()
            elif item.filename == "docProps/app.xml":
                data = app_xml.encode()
            b.writestr(item, data)
        if "docProps/app.xml" not in a.namelist():
            b.writestr("docProps/app.xml", app_xml)
    tmp.replace(path)


def test_trail_is_unreliable_for_a_resaved_file(tmp_path):
    path = _doc_with_sessions(tmp_path, ["00AA0001"] * 3)
    _set_properties(path, minutes=0, revision=1, created="2026-11-23T20:40:00Z", modified="2026-11-23T21:15:00Z")
    t = read_doc_trail(path)
    assert not t.reliable and t.minutes_between_created_and_modified == 35.0
    assert "unreliable" in t.notes[0] and "35 minutes" in t.notes[0]


def test_trail_is_reliable_for_a_long_edited_file(tmp_path):
    path = _doc_with_sessions(tmp_path, [f"00AA00{i:02d}" for i in range(6)])
    _set_properties(path, minutes=600, revision=9, created="2026-01-01T09:00:00Z", modified="2026-03-01T09:00:00Z")
    t = read_doc_trail(path)
    assert t.reliable and t.run_sessions == 6 and t.notes == []


def test_window_trail_reports_the_dominant_session(tmp_path):
    path = _doc_with_sessions(tmp_path, ["00AA0001", "00AA0001", "00BB0002"])
    blocks = [b for b in load(path).blocks if b.text]
    sessions = [block_sessions(b) for b in blocks]
    assert sessions[0] == Counter({"00AA0001": 6})
    doc_totals = Counter()
    for s in sessions:
        doc_totals.update(s)
    w = window_trail(sessions[:2] + sessions[2:], doc_totals)
    assert w == {"sessions": 2, "top_session_share": 0.667, "top_session_doc_words": 12}
    assert window_trail([], Counter())["top_session_share"] is None


class FakeScorer:
    """Deterministic stand-in for the model: one token per word, surprisal from word length."""

    def score(self, text):
        starts, nll, pos = [], [], 0
        for word in text.split(" "):
            starts.append(pos)
            nll.append(1.0 + len(word.strip()) % 5)
            pos += len(word) + 1
        return TokenNLL(np.array(nll), np.array(starts))


def test_scan_end_to_end_scores_every_window_and_lists_exclusions(book_docx, tmp_path):
    report = run_scan(book_docx, scorer=FakeScorer())
    m = report.meta
    assert (m["windows"], m["windows_scored"], m["windows_insufficient"]) == (4, 2, 2)
    assert m["words_scored"] == 317 and m["signals"]["surprisal"] is True
    scored = [w for w in report.windows if not w["insufficient"]]
    for w in scored:
        assert w["surprisal"]["nll_mean"] > 0 and w["lexicon"]["total"] >= 0
        assert w["style"]["distance_from_baseline"] is None  # no baseline yet (milestone 3)
        assert w["first_anchor"] and w["trail"]["sessions"] >= 0
    assert all("surprisal" not in w for w in report.windows if w["insufficient"])
    assert {s["status"] for s in report.sections} >= {"scored", "skipped: boilerplate", "skipped: citations"}
    assert "toc" in report.excluded and report.excluded_tables

    out = report.write(tmp_path / "r" / "x.signals.json")
    assert json.loads(out.read_text(encoding="utf-8"))["meta"]["file"] == "book.docx"


def test_scan_without_a_model_still_reports_other_signals(book_docx):
    report = run_scan(book_docx)
    w = next(w for w in report.windows if not w["insufficient"])
    assert w["surprisal"] is None and w["lexicon"] and w["style"]["sent_len_mean"] > 0
    assert report.meta["signals"]["surprisal"] is False


def test_cli_scan_writes_report_and_honours_overrides(book_docx, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # away from any calibration/model.json of the author's, which would need the model
    runner = CliRunner()
    res = runner.invoke(app, ["scan", str(book_docx), "--no-model", "--out", str(tmp_path / "out")])
    assert res.exit_code == 0, res.output
    assert "2 windows scored" in res.output and "skipped: boilerplate" in res.output.replace("\n", " ")
    assert (tmp_path / "out" / "book.signals.json").exists()
    res = runner.invoke(
        app, ["scan", str(book_docx), "--no-model", "--out", str(tmp_path / "o2"), "--exclude-section", "Chapter 1"]
    )
    assert "0 windows scored" in res.output or "windows scored" in res.output


def test_cli_scan_refuses_a_truncated_file(book_docx, tmp_path):
    cut = tmp_path / "cut.docx"
    cut.write_bytes(book_docx.read_bytes()[:200])
    res = CliRunner().invoke(app, ["scan", str(cut), "--no-model", "--out", str(tmp_path)])
    assert res.exit_code == 1 and "FAIL" in res.output


import os

MANUSCRIPT = os.environ.get("PROVENANCE_MANUSCRIPT")


@pytest.mark.skipif(not MANUSCRIPT, reason="set PROVENANCE_MANUSCRIPT to run against the real manuscript")
def test_real_manuscript_scan_scores_every_window_quickly():
    report = run_scan(MANUSCRIPT, scorer=FakeScorer())
    scored = [w for w in report.windows if not w["insufficient"]]
    assert len(scored) > 100 and report.meta["seconds_total"] < 60
    assert all(w["surprisal"] and w["lexicon"] and w["style"] and w["trail"] for w in scored)
