"""The add-in's one-time setup: certificate and manifest (the registry and certutil calls touch the real PC)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from provenance.addin.install import (ADDIN_ID, create_check_shortcut, make_certificate, remove_check_shortcut, write_ico,
                                      write_manifest)


def test_certificate_is_for_localhost_signed_by_a_local_ca_and_reused(tmp_path):
    x509 = pytest.importorskip("cryptography.x509")  # only the certificate needs it; the manifest tests run without
    crt, key = make_certificate(tmp_path)
    first = crt.stat().st_mtime_ns
    cert = x509.load_pem_x509_certificate(crt.read_bytes())
    names = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    ca = x509.load_pem_x509_certificate((tmp_path / "ca.crt").read_bytes())
    assert cert.issuer == ca.subject and ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca
    assert make_certificate(tmp_path) == (crt, key) and crt.stat().st_mtime_ns == first


def test_manifest_points_at_localhost_and_carries_the_card_titles(tmp_path):
    xml = write_manifest(tmp_path, 47811).read_text(encoding="utf-8")
    assert "https://localhost:47811/taskpane.html" in xml and ADDIN_ID in xml
    assert 'Name="WordApi" MinVersion="1.3"' in xml  # annotations (1.7) are checked at run time, with a fallback
    for title in ("Strong resemblance to AI text", "Mild resemblance to AI text", "Weak resemblance to AI text"):
        assert title in xml
    assert "{" not in xml.split("?>", 1)[1]  # every placeholder filled


def test_the_phrase_card_in_word_points_to_the_pane_for_options(tmp_path):
    xml = write_manifest(tmp_path, 47811).read_text(encoding="utf-8")
    assert '<bt:String id="Card.PhraseSubtitle" DefaultValue="Options are in the Provenance pane"/>' in xml


def test_the_icon_file_is_a_windows_icon_holding_the_add_ins_pictures(tmp_path):
    data = write_ico(tmp_path / "check.ico").read_bytes()
    assert data[:4] == b"\x00\x00\x01\x00"
    count = int.from_bytes(data[4:6], "little")
    entries = [data[6 + 16 * k: 22 + 16 * k] for k in range(count)]
    assert sorted(e[0] for e in entries) == [16, 32, 64, 80]
    for e in entries:
        size, at = int.from_bytes(e[8:12], "little"), int.from_bytes(e[12:16], "little")
        assert data[at: at + 8] == b"\x89PNG\r\n\x1a\n" and at + size <= len(data)


def test_the_shortcut_runs_the_launcher_without_putting_paths_in_the_script(tmp_path):
    calls = []

    def run(args, **kw):
        calls.append((args, kw))
        return SimpleNamespace(returncode=0)

    root = tmp_path / "it's $a `folder"
    root.mkdir()
    assert create_check_shortcut(root, home=tmp_path, run=run) is True
    args, kw = calls[0]
    script, env = args[-1], kw["env"]
    assert args[0] == "powershell" and str(root) not in script and str(tmp_path) not in script
    assert "Provenance check.lnk" in script and "GetFolderPath('Desktop')" in script
    assert env["PV_TARGET"].lower().endswith("pythonw.exe") and env["PV_ROOT"] == str(root)
    assert "-m provenance.addin.launch" in script and Path(env["PV_ICON"]).is_file()


def test_removing_the_shortcut_says_whether_it_worked():
    assert remove_check_shortcut(run=lambda *a, **k: SimpleNamespace(returncode=0)) is True
    assert remove_check_shortcut(run=lambda *a, **k: SimpleNamespace(returncode=1)) is False


def test_check_install_needs_the_project_folder(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from provenance.cli import app

    monkeypatch.chdir(tmp_path)
    out = CliRunner().invoke(app, ["check-install"])
    assert out.exit_code == 1 and "calibration" in out.output
