"""The local service the add-in talks to: static files for the task pane plus a small JSON API.

It binds to 127.0.0.1 only. Requests to ``/api/...`` go to an ``Api`` object (see ``api.py``); everything else
is a file from ``addin/static``.
"""

from __future__ import annotations

import json
import mimetypes
import socket
import ssl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse

from .. import __version__
from .install import ADDIN_HOME, DEFAULT_PORT, STATIC, make_certificate

MAX_BODY = 100 * 1024 * 1024
TOO_LARGE = "This document is too large for the add-in (over 100 MB)."
OFFICE_JS = '<script src="https://appsforoffice.microsoft.com/lib/1/hosted/office.js"></script>'
CHECK_PAGE = '<link rel="stylesheet" href="check.css">\n<script type="module" src="md-word.mjs"></script>'


class _Handler(BaseHTTPRequestHandler):
    server: "AddinServer"

    def log_message(self, fmt: str, *args: Any) -> None:  # quiet: the console is for the author
        pass

    def _send(self, status: int, payload: Optional[dict] = None, body: bytes = b"", ctype: str = "application/json") -> None:
        if payload is not None:
            body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _refuse_other_sites(self, method: str) -> Optional[tuple[int, dict]]:
        """Only the panel served from this address may call the API: not a web page open in some browser."""
        port = self.server.server_address[1]
        own = {f"localhost:{port}", f"127.0.0.1:{port}"}
        if (self.headers.get("Host") or "").lower() not in own:  # stops DNS-rebinding pages
            return 403, {"error": "Requests must come from the add-in on this PC."}
        origin = self.headers.get("Origin")
        if origin and origin.lower().split("://", 1)[-1] not in own:
            return 403, {"error": "Requests must come from the add-in on this PC."}
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if method == "POST" and ctype != "application/json":  # a page cannot send this cross-site without a preflight
            return 415, {"error": "The add-in sends JSON only."}
        return None

    def _dispatch(self, method: str) -> None:
        url = urlparse(self.path)
        if url.path == "/api/status":
            return self._send(200, {"ok": True, "version": __version__, "ready": self.server.api is not None})
        if url.path.startswith("/api/"):
            refusal = self._refuse_other_sites(method)
            if refusal:
                return self._send(*refusal)
            body: dict = {}
            if method == "POST":
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    self.close_connection = True
                    return self._send(413, {"error": TOO_LARGE})
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw or b"{}")
                except json.JSONDecodeError:
                    return self._send(400, {"error": "The request was not valid JSON."})
            if self.server.api is None:
                return self._send(503, {"error": "The detector is still loading; try again in a moment."})
            query = {k: v[-1] for k, v in parse_qs(url.query).items()}
            status, payload = self.server.api.handle(method, url.path[len("/api") :], query, body)
            return self._send(status, payload if payload is not None else None)
        if method != "GET":
            return self._send(405, {"error": "Not allowed."})
        rel = url.path.lstrip("/") or "taskpane.html"
        if rel == "check.html":  # the same panel in a browser: a stand-in takes the place of Office
            page = (STATIC / "taskpane.html").read_text(encoding="utf-8").replace(OFFICE_JS, CHECK_PAGE)
            return self._send(200, body=page.encode("utf-8"), ctype="text/html")
        target = (STATIC / rel).resolve()
        if STATIC.resolve() not in target.parents or not target.is_file():
            return self._send(404, {"error": "Not found."})
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix in (".js", ".mjs"):  # Windows can map .js to text/plain, which browsers refuse for modules
            ctype = "text/javascript"
        self._send(200, body=target.read_bytes(), ctype=ctype)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")


class AddinServer(ThreadingHTTPServer):
    daemon_threads = True
    # Never share the port: on Windows a second copy could otherwise bind it too, and Word would talk to whichever
    # answered (an old copy still running elsewhere, say). A second start fails instead.
    allow_reuse_address = not hasattr(socket, "SO_EXCLUSIVEADDRUSE")  # elsewhere reuse only skips TIME_WAIT on restart

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, address, api=None):
        super().__init__(address, _Handler)
        self.api = api


def make_server(port: int = DEFAULT_PORT, tls: bool = True, home: Path = ADDIN_HOME, api=None) -> AddinServer:
    """A server on 127.0.0.1:``port`` (0 picks a free port). With ``tls`` it uses the add-in's local certificate."""
    srv = AddinServer(("127.0.0.1", port), api)
    if tls:
        crt, key = make_certificate(home)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    return srv
