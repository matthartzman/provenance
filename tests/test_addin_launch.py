"""The desktop icon: start the service if need be, hand it the file, open the page. No window appears in these tests."""

import contextlib
import socket
import threading

import pytest

pytest.importorskip("cryptography")

from provenance.addin import launch
from provenance.addin.server import make_server


class Pages:
    """A service that opens pages, over the same HTTPS server as the real one."""

    def __init__(self, status=200, payload=None):
        self.status, self.payload, self.asked = status, payload or {"doc": "d1"}, []

    def handle(self, method, path, query, body):
        self.asked.append((method, path, body))
        return self.status, self.payload


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The launcher with its windows, browser and service start replaced; records what it did."""
    seen = {"browser": [], "errors": [], "started": 0, "picked": []}
    servers = []
    monkeypatch.setattr(launch, "HOME", tmp_path)
    monkeypatch.setattr(launch, "PORT", free_port())
    (tmp_path / "launch.token").write_text("the-token", encoding="utf-8")
    monkeypatch.setattr(launch.webbrowser, "open", seen["browser"].append)
    monkeypatch.setattr(launch, "show_error", seen["errors"].append)
    monkeypatch.setattr(launch, "loading_window", lambda: contextlib.nullcontext(lambda: None))

    def serve(api):
        srv = make_server(port=launch.PORT, home=tmp_path, api=api)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return srv

    class Running:
        def poll(self):
            return None

    def start():
        seen["started"] += 1
        serve(seen["api"])
        return Running()

    monkeypatch.setattr(launch, "start_service", start)
    seen["serve"], seen["api"] = serve, Pages()
    seen["page"] = tmp_path / "about.md"
    seen["page"].write_text("Words.\n", encoding="utf-8")
    yield seen
    for srv in servers:
        srv.shutdown()
        srv.server_close()


def test_a_running_service_is_given_the_file_and_the_page_opens(world):
    world["serve"](world["api"])
    assert launch.main([str(world["page"])]) == 0, world["errors"]
    assert world["api"].asked == [("POST", "/md/open", {"token": "the-token", "path": str(world["page"])})]
    assert world["browser"] == [f"https://localhost:{launch.PORT}/check.html?doc=d1"] and world["started"] == 0


def test_a_service_that_is_not_running_is_started_once(world):
    assert launch.service_state(launch.PORT) == "down"
    assert launch.main([str(world["page"])]) == 0, world["errors"]
    assert world["started"] == 1 and world["browser"] and launch.service_state(launch.PORT) == "ready"


def test_a_service_still_loading_is_waited_for_not_started_again(world, monkeypatch):
    states = iter(["loading", "loading", "ready"])
    monkeypatch.setattr(launch, "service_state", lambda port: next(states))
    monkeypatch.setattr(launch, "request_open", lambda port, token, path: "d2")
    monkeypatch.setattr(launch, "PAUSE", 0)
    assert launch.main([str(world["page"])]) == 0
    assert world["started"] == 0 and world["browser"][0].endswith("doc=d2")


def test_a_port_taken_but_silent_counts_as_loading(world):
    with socket.socket() as s:  # as while the real service loads its detector: the port is taken, nothing answers yet
        s.bind(("127.0.0.1", launch.PORT))
        s.listen()
        assert launch.service_state(launch.PORT) == "loading"


def test_a_service_that_dies_while_loading_is_reported(world, monkeypatch):
    class Dead:
        def poll(self):
            return 1

    monkeypatch.setattr(launch, "start_service", lambda: Dead())
    monkeypatch.setattr(launch, "PAUSE", 0)
    assert launch.main([str(world["page"])]) == 1
    assert "provenance serve" in world["errors"][0] and not world["browser"]


def test_an_older_service_is_explained(world):
    world["serve"](Pages(404, {"error": "Not found."}))
    assert launch.main([str(world["page"])]) == 1
    assert "close its window and try again" in world["errors"][0] and not world["browser"]


def test_the_services_own_words_are_shown_when_it_refuses(world):
    world["serve"](Pages(400, {"error": "Provenance check opens .md files."}))
    assert launch.main([str(world["page"])]) == 1
    assert world["errors"] == ["Provenance check opens .md files."]


def test_a_cancelled_picker_does_nothing(world, monkeypatch):
    monkeypatch.setattr(launch, "pick_file", lambda start: "")
    assert launch.main([]) == 0
    assert world["started"] == 0 and not world["browser"] and not world["errors"]


def test_the_picker_starts_in_the_folder_used_last(world, monkeypatch):
    world["serve"](world["api"])
    starts = []

    def pick(start):
        starts.append(start)
        return str(world["page"])

    monkeypatch.setattr(launch, "pick_file", pick)
    assert launch.main([]) == 0 and launch.main([]) == 0
    assert starts[1] == str(world["page"].parent)


def test_the_command_line_gives_an_absolute_path(world, monkeypatch):
    world["serve"](world["api"])
    monkeypatch.chdir(world["page"].parent)
    assert launch.main(["about.md"]) == 0
    assert world["api"].asked[0][2]["path"] == str(world["page"])
