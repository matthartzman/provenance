"""The Anthropic key from the command line, and Claude-written calibration samples counted in the usage log."""

import io
import json
import sys

import pytest
from typer.testing import CliRunner

from provenance.cli import app

runner = CliRunner()
win = pytest.mark.skipif(sys.platform != "win32", reason="the key is kept with Windows' own encryption")


@pytest.fixture
def home(tmp_path, monkeypatch):
    import provenance.addin.install as install
    monkeypatch.setattr(install, "ADDIN_HOME", tmp_path)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return tmp_path


@win
def test_api_key_is_typed_once_hidden_and_kept(home):
    r = runner.invoke(app, ["api-key"], input="sk-ant-test-not-real-4321\n")
    assert r.exit_code == 0 and "4321" in r.output and "sk-ant-test" not in r.output
    from provenance.addin.keystore import load_key
    assert load_key(home) == "sk-ant-test-not-real-4321"
    r = runner.invoke(app, ["api-key", "--status"])
    assert "ending 4321" in r.output
    assert runner.invoke(app, ["api-key", "--forget"]).exit_code == 0 and load_key(home) is None


def test_generate_ai_with_claude_says_how_to_give_the_key(home):
    r = runner.invoke(app, ["generate-ai", "--backend", "anthropic", "--count", "1", "--yes"])
    assert r.exit_code == 1 and "provenance api-key" in r.output


@win
def test_generate_ai_with_claude_uses_the_saved_key_and_counts_tokens(home, tmp_path, monkeypatch):
    import provenance.aigen as aigen
    from provenance.addin.keystore import save_key
    save_key(home, "sk-ant-test-not-real-4321")
    words = " ".join(["word"] * 400)
    reply = {"content": [{"type": "text", "text": words}], "usage": {"input_tokens": 80, "output_tokens": 520}}
    seen = []

    def fake(req, timeout=0):
        seen.append(req.headers.get("X-api-key"))
        assert json.loads(req.data)["max_tokens"] == 4000  # reasoning counts against the cap: a sample must not be cut short
        return io.BytesIO(json.dumps(reply).encode())
    monkeypatch.setattr(aigen.urllib.request, "urlopen", fake)
    out = tmp_path / "samples"
    r = runner.invoke(app, ["generate-ai", "--backend", "anthropic", "--count", "2", "--yes", "--folder", str(out)])
    assert r.exit_code == 0, r.output
    assert seen == ["sk-ant-test-not-real-4321"] * 2
    rows = [json.loads(l) for l in (home / "claude_usage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [x["purpose"] for x in rows] == ["calibration samples"] * 2 and rows[0]["output_tokens"] == 520
