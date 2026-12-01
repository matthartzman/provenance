import csv

import pytest
import yaml
from docx import Document
from typer.testing import CliRunner

from conftest import words
from provenance.aigen import build_requests, estimate_output_tokens, generate
from provenance.cli import app
from provenance.corpus import load_ai_corpus
from provenance.sources import collect, load_specs, summarize
from test_mail import eng, message, write_mbox


def docx(path, n_paragraphs, tag):
    d = Document()
    for i in range(n_paragraphs):
        d.add_paragraph(eng(60, f"{tag}{i}"))
    d.save(path)


def build(tmp_path, attested=True):
    cal = tmp_path / "calibration"
    (cal / "docs").mkdir(parents=True)
    (cal / "other").mkdir()
    (cal / "ai").mkdir()
    write_mbox(cal, [message(eng(130, f"m{i}"), (2019, 1 + i % 12, 1 + i)) for i in range(8)])
    docx(cal / "docs" / "report.docx", 6, "rep")
    docx(cal / "docs" / "report v2.docx", 6, "rep")  # same text: a second version
    (cal / "other" / "book.txt").write_text("\n\n".join(eng(60, f"bk{i}") for i in range(5)), encoding="utf-8")
    (cal / "other" / "manifest.csv").write_text("file,year,source,license\nbook.txt,2015,Press,public domain\n", encoding="utf-8")
    (cal / "ai" / "gen.txt").write_text("\n\n".join(eng(60, f"ai{i}") for i in range(5)), encoding="utf-8")
    (cal / "ai" / "manifest.csv").write_text("file,model,edit_level\ngen.txt,some-model,unedited\n", encoding="utf-8")
    spec = {
        "sources": [
            {"id": "mail", "stratum": "A", "kind": "email-export", "path": "calibration/sent.mbox", "date_limit": "2022-01-01", "attested_sole_author": attested},
            {"id": "docs", "stratum": "D", "kind": "docx", "path": "calibration/docs", "attested_sole_author": attested},
            {"id": "other", "stratum": "E", "kind": "other-human-folder", "path": "calibration/other"},
            {"id": "ai", "stratum": "AI", "kind": "ai-folder", "path": "calibration/ai"},
            {"id": "li", "stratum": "C", "kind": "linkedin-export", "path": "calibration/none", "attested_sole_author": True},
        ]
    }
    (cal / "sources.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")
    return cal / "sources.yaml"


def test_collect_gathers_every_stratum_and_merges_versions(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c = collect(build(tmp_path))
    s = summarize(c)
    assert {"A", "D", "E", "AI"} <= set(s["strata"])
    assert s["strata"]["D"]["sources"] == 1 and c.duplicates >= 1  # the second version was merged
    assert all(x.stratum in ("A", "D") for x in c.own) and all(x.stratum == "E" for x in c.other)
    assert all(x.stratum == "AI" and x.meta["edit_level"] == "unedited" for x in c.ai)
    assert ("li", "LinkedIn is unused") in c.skipped
    assert not any(s["checks"].values())  # tiny test data: every requirement is reported as missing


def test_unattested_own_sources_are_not_used(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    c = collect(build(tmp_path, attested=False))
    assert not c.own and {"mail", "docs"} <= {name for name, _ in c.skipped}


def test_load_specs_requires_known_fields(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    specs = load_specs(build(tmp_path))
    assert [x.stratum for x in specs] == ["A", "D", "E", "AI", "C"]


def test_ai_corpus_validates_edit_levels(tmp_path):
    folder = tmp_path / "ai"
    folder.mkdir()
    (folder / "a.txt").write_text("\n\n".join(eng(60, f"a{i}") for i in range(5)), encoding="utf-8")
    (folder / "b.txt").write_text("\n\n".join(eng(60, f"b{i}") for i in range(5)), encoding="utf-8")
    (folder / "manifest.csv").write_text("file,model,edit_level\na.txt,m,light\nb.txt,m,sorta\nmissing.txt,m,heavy\n", encoding="utf-8")
    c = load_ai_corpus(folder)
    assert {s.source_id for s in c.samples} == {"a.txt"} and c.samples[0].meta["edit_level"] == "light"
    assert dict(c.skipped)["b.txt"].startswith("edit_level must be") and dict(c.skipped)["missing.txt"] == "file not found"


def test_generate_ai_writes_files_and_manifest_without_personal_text(tmp_path):
    seen = []

    def fake(prompt):
        seen.append(prompt)
        return eng(200, "gen")

    written = generate(tmp_path / "ai", 5, fake, "test-model")
    assert [p.name for p in written] == [f"gen-00{i}.txt" for i in range(1, 6)]
    rows = list(csv.DictReader(open(tmp_path / "ai" / "manifest.csv")))
    assert [r["edit_level"] for r in rows] == ["unedited"] * 5 and rows[0]["model"] == "test-model"
    assert all(p.startswith("Write about ") and "no commentary" in p for p in seen)
    generate(tmp_path / "ai", 2, fake, "test-model")  # a second run appends, never overwrites
    assert (tmp_path / "ai" / "gen-007.txt").exists() and len(list(csv.DictReader(open(tmp_path / "ai" / "manifest.csv")))) == 7


def test_request_builder_is_deterministic_and_estimates_tokens():
    assert build_requests(30, seed=1) == build_requests(30, seed=1)
    assert estimate_output_tokens(build_requests(10)) > 1000


def test_cli_sources_reports_missing_requirements(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(app, ["sources", str(build(tmp_path))])
    out = res.output.replace("\n", " ")
    assert res.exit_code == 1 and "missing" in out and "A  mail before 2022" in out
    assert CliRunner().invoke(app, ["sources", str(tmp_path / "nope.yaml")]).exit_code == 1


def test_cli_generate_ai_needs_a_key(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    res = CliRunner().invoke(app, ["generate-ai", "--folder", str(tmp_path / "ai"), "--count", "3", "--yes"])
    assert res.exit_code == 1 and "ANTHROPIC_API_KEY" in res.output


def test_the_starter_sources_file_is_valid():
    from pathlib import Path

    starter = Path(__file__).resolve().parents[1] / "docs" / "sources.starter.yaml"
    specs = load_specs(starter)
    assert [s.stratum for s in specs] == ["D", "D", "D", "D", "A", "B", "E", "AI"]
    kinds = {"docx", "email-export", "other-human-folder", "ai-folder"}
    assert all(s.kind in kinds for s in specs)
    assert all(s.attested for s in specs if s.stratum in ("A", "B", "D"))
    assert [s.only for s in specs if s.only] == ["italics"]
    assert len({s.id for s in specs}) == len(specs)
