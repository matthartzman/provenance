"""The add-in's local service: loopback only, static files, status and the upload limit."""

import json
import threading
import urllib.error
import urllib.request

import pytest

from provenance.addin import server as srv_mod
from provenance.addin.server import make_server


@pytest.fixture
def running():
    srv = make_server(port=0, tls=False)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}", srv
    srv.shutdown()
    srv.server_close()


def _get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.read()


def test_binds_to_loopback_only(running):
    _, srv = running
    assert srv.server_address[0] == "127.0.0.1"


def test_status_and_static_files(running):
    base, _ = running
    status, body = _get(base + "/api/status")
    assert status == 200 and json.loads(body)["ok"] is True
    status, body = _get(base + "/icon-32.png")
    assert status == 200 and body.startswith(b"\x89PNG")


def test_paths_outside_the_static_folder_are_refused(running):
    base, _ = running
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(base + "/../install.py")
    assert e.value.code == 404


def test_api_without_a_loaded_detector_says_so(running):
    base, _ = running
    req = urllib.request.Request(base + "/api/scan", data=b"{}", method="POST", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 503


def test_upload_size_limit(running, monkeypatch):
    base, _ = running
    monkeypatch.setattr(srv_mod, "MAX_BODY", 1000)
    req = urllib.request.Request(base + "/api/scan", data=b"x" * 1001, method="POST", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 413 and "too large" in json.loads(e.value.read())["error"]


def test_panel_scripts_are_served_as_javascript(running):
    base, _ = running
    for name in ("taskpane.js", "logic.mjs"):
        with urllib.request.urlopen(f"{base}/{name}") as r:
            assert r.headers["Content-Type"] == "text/javascript"


def _post(base, path, headers):
    req = urllib.request.Request(base + path, data=b"{}", method="POST", headers=headers)
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    return e.value.code


def test_web_pages_cannot_call_the_api(running):
    base, _ = running
    assert _post(base, "/api/settings", {"Content-Type": "text/plain"}) == 415  # a form or text post needs no preflight
    assert _post(base, "/api/settings", {"Content-Type": "application/json", "Origin": "https://evil.example"}) == 403
    assert _post(base, "/api/settings", {"Content-Type": "application/json", "Host": "evil.example:47811"}) == 403
    # the panel's own origin is fine (503 here only because no detector is loaded)
    port = base.rsplit(":", 1)[1]
    assert _post(base, "/api/settings", {"Content-Type": "application/json", "Origin": f"https://localhost:{port}"}) == 503


def test_serve_says_which_packages_to_install_when_the_model_libraries_are_missing(monkeypatch):
    from typer.testing import CliRunner

    import provenance.addin.api as api_mod
    from provenance.cli import app
    from provenance.signals.surprisal import ScorerUnavailable

    def missing():
        raise ScorerUnavailable("model libraries missing: run `uv sync --extra ml`")

    monkeypatch.setattr(api_mod, "build_default_api", missing)
    monkeypatch.setattr(srv_mod, "make_server", lambda **kw: type("Srv", (), {"server_close": lambda self: None})())
    res = CliRunner().invoke(app, ["serve"])
    assert res.exit_code == 1
    assert "uv sync --extra ml --extra addin" in res.output and "Traceback" not in res.output


def test_a_second_service_on_the_same_port_is_refused(running):
    # On Windows two servers could share a port, and Word would talk to whichever answered: an old copy, say
    _, srv = running
    with pytest.raises(OSError):
        make_server(port=srv.server_address[1], tls=False)


def test_serve_says_when_the_service_is_already_running_before_loading_the_detector(monkeypatch):
    from typer.testing import CliRunner

    import provenance.addin.api as api_mod
    from provenance.cli import app

    def busy(**kw):
        raise OSError(10048, "Only one usage of each socket address is normally permitted")

    def never():
        raise AssertionError("loaded the detector before finding the port taken")

    monkeypatch.setattr(srv_mod, "make_server", busy)
    monkeypatch.setattr(api_mod, "build_default_api", never)
    res = CliRunner().invoke(app, ["serve"])
    assert res.exit_code == 1
    assert "already running" in res.output and "Traceback" not in res.output
