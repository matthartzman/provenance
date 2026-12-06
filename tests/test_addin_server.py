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
    req = urllib.request.Request(base + "/api/scan", data=b"{}", method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 503


def test_upload_size_limit(running, monkeypatch):
    base, _ = running
    monkeypatch.setattr(srv_mod, "MAX_BODY", 1000)
    req = urllib.request.Request(base + "/api/scan", data=b"x" * 1001, method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req)
    assert e.value.code == 413 and "too large" in json.loads(e.value.read())["error"]


def test_panel_scripts_are_served_as_javascript(running):
    base, _ = running
    for name in ("taskpane.js", "logic.mjs"):
        with urllib.request.urlopen(f"{base}/{name}") as r:
            assert r.headers["Content-Type"] == "text/javascript"
