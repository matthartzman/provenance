"""The "Provenance check" desktop icon: pick a Markdown file (or drop one on the icon), start the service if it is not
running, and open the file in the check page.

It runs without a console (pythonw), so anything wrong is said in a message box.
"""

from __future__ import annotations

import contextlib
import json
import os
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Optional

from .install import ADDIN_HOME, DEFAULT_PORT

HOME, PORT = ADDIN_HOME, DEFAULT_PORT
PAUSE = 1.0  # seconds between looks while the service loads
LOAD_LIMIT = 600
TITLE = "Provenance check"
RESTART = "The Provenance service now running cannot open this file: close its window and try again."
NOT_STARTED = ("The Provenance service did not start. To see why, open the project folder in a terminal and run: "
               "uv run provenance serve")


class LaunchError(Exception):
    """Something the author is told in a message box."""


def _call(port: int, path: str, body: Optional[dict] = None, timeout: float = 30):
    ca = HOME / "ca.crt"
    context = ssl.create_default_context(cafile=str(ca) if ca.is_file() else None)
    # 127.0.0.1, not localhost: the service listens there only, and Windows is slow to give up on the other address
    request = urllib.request.Request(f"https://127.0.0.1:{port}/api{path}", method="GET" if body is None else "POST",
                                     data=None if body is None else json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=context))
    with opener.open(request, timeout=timeout) as reply:
        return json.loads(reply.read() or b"{}")


def service_state(port: int) -> str:
    """"down", "loading" or "ready". While it loads its detector the service holds the port but does not answer."""
    try:
        return "ready" if _call(port, "/status", timeout=5).get("ready") else "loading"
    except (OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, ssl.SSLCertVerificationError):
            raise LaunchError(RESTART) from exc
        return "loading" if isinstance(reason, TimeoutError) or "timed out" in str(reason) else "down"


def request_open(port: int, token: str, path: str) -> str:
    try:
        return _call(port, "/md/open", {"token": token, "path": path})["doc"]
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            raise LaunchError(RESTART) from exc
        try:
            said = json.loads(exc.read())["error"]
        except (ValueError, KeyError, OSError):
            said = f"The service answered {exc.code}."
        raise LaunchError(said) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise LaunchError(f"The service did not answer: {getattr(exc, 'reason', exc)}") from exc


def start_service() -> subprocess.Popen:
    """The same service `provenance serve` runs, in its own minimised window (closing that window stops it)."""
    python = Path(sys.executable).with_name("python.exe")
    options: dict = {}
    if os.name == "nt":
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = 7  # minimised, without taking the focus
        options = {"creationflags": subprocess.CREATE_NEW_CONSOLE, "startupinfo": info}
    return subprocess.Popen([str(python) if python.is_file() else sys.executable, "-m", "provenance.cli", "serve"], **options)


@contextlib.contextmanager
def loading_window():
    """A small window saying the detector is loading; yields a function that keeps it alive."""
    import tkinter

    root = tkinter.Tk()
    root.title(TITLE)
    root.attributes("-topmost", True)
    tkinter.Label(root, text="Loading the detector…\nThe first time takes about a minute.", padx=40, pady=24).pack()
    try:
        yield root.update
    finally:
        root.destroy()


def pick_file(start: str) -> str:
    import tkinter
    from tkinter import filedialog

    root = tkinter.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    try:
        return filedialog.askopenfilename(parent=root, title="Choose a page to check", initialdir=start or None,
                                          filetypes=[("Web pages (Markdown, YAML)", "*.md *.markdown *.yaml *.yml")]) or ""
    finally:
        root.destroy()


def show_error(message: str) -> None:
    if os.name == "nt":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, TITLE, 0x10 | 0x40000)  # error icon, on top
    else:
        print(message, file=sys.stderr)


def _wait_for_service() -> None:
    state = service_state(PORT)
    if state == "ready":
        return
    process = start_service() if state == "down" else None
    deadline = time.monotonic() + LOAD_LIMIT
    with loading_window() as keep_alive:
        while state != "ready":
            if time.monotonic() > deadline:
                raise LaunchError(RESTART)
            keep_alive()
            time.sleep(PAUSE)
            state = service_state(PORT)
            if state == "down" and (process is None or process.poll() is not None):
                raise LaunchError(NOT_STARTED)


def _last_folder() -> str:
    try:
        return str(json.loads((HOME / "launch.json").read_text(encoding="utf-8")).get("folder") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def main(argv: Optional[list[str]] = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        path = argv[0] if argv else pick_file(_last_folder())
        if not path:
            return 0
        path = os.path.abspath(path)
        _wait_for_service()
        try:
            token = (HOME / "launch.token").read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise LaunchError(RESTART) from exc
        doc = request_open(PORT, token, path)
        HOME.mkdir(parents=True, exist_ok=True)
        (HOME / "launch.json").write_text(json.dumps({"folder": os.path.dirname(path)}), encoding="utf-8")
        webbrowser.open(f"https://localhost:{PORT}/check.html?doc={doc}")
        return 0
    except LaunchError as exc:
        show_error(str(exc))
    except Exception as exc:  # no console to print to
        show_error(f"The file could not be opened: {exc}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
