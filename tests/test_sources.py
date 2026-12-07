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


def test_cli_generate_ai_needs_a_key_for_the_anthropic_backend(tmp_path, monkeypatch):
    import provenance.addin.install as install
    monkeypatch.setattr(install, "ADDIN_HOME", tmp_path / "home")  # never the real saved key: a test must not spend tokens
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    res = CliRunner().invoke(app, ["generate-ai", "--backend", "anthropic", "--folder", str(tmp_path / "ai"), "--count", "3", "--yes"])
    assert res.exit_code == 1 and "provenance api-key" in res.output


def test_the_starter_sources_file_is_valid():
    """Checks structure only, so the author can add entries to the starter without breaking this."""
    from pathlib import Path

    starter = Path(__file__).resolve().parents[1] / "docs" / "sources.starter.yaml"
    specs = load_specs(starter)
    assert specs
    kinds = {"docx", "email-export", "other-human-folder", "ai-folder", "linkedin-export"}
    assert all(s.kind in kinds and s.stratum in {"A", "B", "C", "D", "E", "AI"} for s in specs)
    assert all(s.attested for s in specs if s.stratum in ("A", "B", "D") and s.kind != "linkedin-export")
    assert all(s.only in (None, "italics") for s in specs)
    assert len({s.id for s in specs}) == len(specs)


# ---------------------------------------------------------------- Ollama backend

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

from provenance.aigen import OllamaError, ollama_completer, ollama_models, tidy


class FakeOllama(BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *a):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self._send(200, {"models": [{"name": "llama3.1:latest"}, {"name": "qwen2.5:7b"}]})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeOllama.requests.append(body)
        if body["model"] == "missing":
            return self._send(404, {"error": "model 'missing' not found"})
        text = "<think>planning</think>Sure, here is the text:\n" + eng(200, "olla")
        self._send(200, {"message": {"role": "assistant", "content": text}})


@pytest.fixture
def ollama_server():
    FakeOllama.requests = []
    server = HTTPServer(("127.0.0.1", 0), FakeOllama)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def test_tidy_removes_thinking_leadin_fences_and_quotes():
    assert tidy("<think>x</think>\nHere is the memo:\nThe memo text goes here.") == "The memo text goes here."
    assert tidy("```\nBody of text.\n```") == "Body of text."
    assert tidy('"Quoted whole answer."') == "Quoted whole answer."
    assert tidy("A single line.") == "A single line."


def test_ollama_lists_models_and_generates(ollama_server, tmp_path):
    assert ollama_models(ollama_server) == ["llama3.1:latest", "qwen2.5:7b"]
    written = generate(tmp_path / "ai", 3, ollama_completer("llama3.1", ollama_server), "llama3.1")
    text = written[0].read_text()
    assert "olla0" in text and "think" not in text and not text.startswith("Sure")
    sent = FakeOllama.requests
    assert [r["options"]["seed"] for r in sent] == [1, 2, 3]  # a different seed for each sample
    assert all(r["stream"] is False and r["messages"][0]["content"].startswith("Write about ") for r in sent)
    assert load_ai_corpus(tmp_path / "ai").samples  # the output flows straight into calibration


def test_ollama_errors_are_clear(ollama_server):
    with pytest.raises(OllamaError, match="not found"):
        ollama_completer("missing", ollama_server)("hello")
    with pytest.raises(OllamaError, match="cannot reach"):
        ollama_models("http://127.0.0.1:9", timeout=1)


def test_cli_generate_ai_with_ollama(ollama_server, tmp_path):
    runner = CliRunner()
    args = ["generate-ai", "--host", ollama_server, "--folder", str(tmp_path / "ai")]
    assert "llama3.1:latest" in runner.invoke(app, args + ["--list-models"]).output
    assert runner.invoke(app, args + ["--count", "2", "--yes"]).exit_code == 1  # no model chosen
    res = runner.invoke(app, args + ["--model", "llama3.1", "--count", "2", "--yes"])
    assert res.exit_code == 0, res.output
    assert "nothing leaves your PC" in " ".join(res.output.split()) and (tmp_path / "ai" / "gen-002.txt").exists()
    bad = runner.invoke(app, args + ["--model", "nope", "--count", "1", "--yes"])
    assert bad.exit_code == 1 and "not installed" in bad.output
    assert runner.invoke(app, ["generate-ai", "--host", "http://127.0.0.1:9", "--model", "x"]).exit_code == 1


def test_short_outputs_are_requested_again(tmp_path):
    calls = []

    def sometimes_short(prompt):
        calls.append(prompt)
        return "far too short" if len(calls) == 1 else eng(200, "retry")

    (path,) = generate(tmp_path / "ai", 1, sometimes_short, "m")
    assert len(calls) == 2 and "at least 200 words" in calls[1] and "retry0" in path.read_text()
    assert load_ai_corpus(tmp_path / "ai").samples


def test_generated_samples_are_long_enough_to_score():
    from provenance.aigen import REGISTERS

    assert min(w for _, w in REGISTERS) >= 200


def test_pooled_ai_windows_name_the_files_they_hold(tmp_path):
    folder = tmp_path / "ai"
    folder.mkdir()
    for i in range(4):
        (folder / f"s{i}.txt").write_text(eng(120, f"s{i}"), encoding="utf-8")
    (folder / "manifest.csv").write_text("file,model,edit_level\n" + "".join(f"s{i}.txt,m,unedited\n" for i in range(4)), encoding="utf-8")
    c = load_ai_corpus(folder, window_words=300)
    assert [s.meta["files"] for s in c.samples] == [["s0.txt", "s1.txt", "s2.txt", "s3.txt"]]  # 480 words: one window
    c = load_ai_corpus(folder, window_words=150)
    assert all(s.meta["files"] == [s.source_id] for s in c.samples)  # not pooled: the window's own file
