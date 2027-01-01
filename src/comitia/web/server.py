"""The loopback HTTP server behind ``comitia ui``.

It starts model sessions on the user's accounts, so it is built for a hostile
browser, the way crossby's UI server is:

- it binds loopback only;
- every API request needs the token made at start, compared in constant time;
- the ``Host`` header must name loopback, which defeats DNS rebinding;
- a cross-origin ``Origin`` is refused, so no other page can drive it;
- every path the page sends is kept inside the project.

The static shell (HTML, CSS, JS) is served without the token, because a
``<script>`` tag cannot send a header; it holds nothing and does nothing
without one.
"""

from __future__ import annotations

import json
import re
import secrets
import sys
from collections.abc import Callable
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

from crossby import api

from comitia import control
from comitia.web.service import ApiError, Service

STATIC_ROOT = Path(__file__).parent / "static"
_STATIC_ASSETS = {
    "index.html": (STATIC_ROOT / "index.html", "text/html"),
    "api.js": (STATIC_ROOT / "api.js", "text/javascript"),
    "app.js": (STATIC_ROOT / "app.js", "text/javascript"),
    "attention.js": (STATIC_ROOT / "attention.js", "text/javascript"),
    "chat.js": (STATIC_ROOT / "chat.js", "text/javascript"),
    "composer.js": (STATIC_ROOT / "composer.js", "text/javascript"),
    "drafts.js": (STATIC_ROOT / "drafts.js", "text/javascript"),
    "editor.js": (STATIC_ROOT / "editor.js", "text/javascript"),
    "exchange.js": (STATIC_ROOT / "exchange.js", "text/javascript"),
    "faces.js": (STATIC_ROOT / "faces.js", "text/javascript"),
    "files.js": (STATIC_ROOT / "files.js", "text/javascript"),
    "flow.js": (STATIC_ROOT / "flow.js", "text/javascript"),
    "newchat.js": (STATIC_ROOT / "newchat.js", "text/javascript"),
    "outputs.js": (STATIC_ROOT / "outputs.js", "text/javascript"),
    "panel.js": (STATIC_ROOT / "panel.js", "text/javascript"),
    "plan.js": (STATIC_ROOT / "plan.js", "text/javascript"),
    "recipe-form.js": (STATIC_ROOT / "recipe-form.js", "text/javascript"),
    "request.js": (STATIC_ROOT / "request.js", "text/javascript"),
    "results.js": (STATIC_ROOT / "results.js", "text/javascript"),
    "run.js": (STATIC_ROOT / "run.js", "text/javascript"),
    "runs.js": (STATIC_ROOT / "runs.js", "text/javascript"),
    "settings.js": (STATIC_ROOT / "settings.js", "text/javascript"),
    "text.js": (STATIC_ROOT / "text.js", "text/javascript"),
    "ui.js": (STATIC_ROOT / "ui.js", "text/javascript"),
    "styles.css": (STATIC_ROOT / "styles.css", "text/css"),
}
MAX_BODY_BYTES = 2 * 1024 * 1024
TOKEN_HEADER = "X-Comitia-Token"
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_CLIENT_DISCONNECTS = (ConnectionResetError, ConnectionAbortedError, BrokenPipeError, TimeoutError)

Handler = Callable[[Service, tuple[str, ...], dict[str, Any]], dict[str, Any]]


def _query(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return str(value) if value is not None else None


# (method, path pattern) -> what to call. A GET's query string arrives as the payload.
_ROUTES: list[tuple[str, re.Pattern[str], Handler]] = [
    ("GET", re.compile(r"/api/workspace"), lambda s, a, p: s.workspace()),
    (
        "GET",
        re.compile(r"/api/project"),
        lambda s, a, p: s.project(include_tools=_query(p, "tools") != "skip"),
    ),
    ("POST", re.compile(r"/api/setup/check"), lambda s, a, p: s.check_setup()),
    ("POST", re.compile(r"/api/setup/preview"), lambda s, a, p: s.setup(preview=True)),
    ("POST", re.compile(r"/api/setup"), lambda s, a, p: s.setup()),
    ("GET", re.compile(r"/api/recipes"), lambda s, a, p: s.recipes()),
    ("POST", re.compile(r"/api/recipes/validate"), lambda s, a, p: s.validate(p)),
    ("GET", re.compile(r"/api/recipes/([^/]+)"), lambda s, a, p: s.recipe(a[0])),
    ("PUT", re.compile(r"/api/recipes/([^/]+)"), lambda s, a, p: s.save_recipe(a[0], p)),
    ("DELETE", re.compile(r"/api/recipes/([^/]+)"), lambda s, a, p: s.delete_recipe(a[0], p)),
    ("GET", re.compile(r"/api/files"), lambda s, a, p: s.files(_query(p, "path"))),
    ("POST", re.compile(r"/api/check"), lambda s, a, p: s.check(p)),
    ("GET", re.compile(r"/api/runs"), lambda s, a, p: s.runs()),
    ("POST", re.compile(r"/api/runs"), lambda s, a, p: s.start(p)),
    ("GET", re.compile(r"/api/runs/(\d+)"), lambda s, a, p: s.run(a[0], poll=p.get("poll") == "1")),
    ("GET", re.compile(r"/api/runs/(\d+)/material"), lambda s, a, p: s.material(a[0])),
    (
        "GET",
        re.compile(r"/api/runs/(\d+)/turns/([^/]+)"),
        lambda s, a, p: s.turn(a[0], a[1], _query(p, "source")),
    ),
    ("POST", re.compile(r"/api/runs/(\d+)/stop"), lambda s, a, p: s.stop(a[0])),
    (
        "GET",
        re.compile(r"/api/runs/(\d+)/resume"),
        lambda s, a, p: s.resumption(a[0], _query(p, "uncertain")),
    ),
    ("GET", re.compile(r"/api/chats"), lambda s, a, p: s.chats()),
    (
        "GET",
        re.compile(r"/api/chats/(\d+)"),
        lambda s, a, p: s.chat(a[0], poll=p.get("poll") == "1"),
    ),
    ("POST", re.compile(r"/api/chats/(\d+)/say"), lambda s, a, p: s.say(a[0], p)),
    ("POST", re.compile(r"/api/chats/(\d+)/resend"), lambda s, a, p: s.resend(a[0])),
    ("GET", re.compile(r"/api/compare/(\d+)/(\d+)"), lambda s, a, p: s.compare(a[0], a[1])),
    ("POST", re.compile(r"/api/runs/(\d+)/resume"), lambda s, a, p: s.resume(a[0], p)),
    ("POST", re.compile(r"/api/runs/(\d+)/post/preview"), lambda s, a, p: s.post_preview(a[0], p)),
    ("POST", re.compile(r"/api/runs/(\d+)/post"), lambda s, a, p: s.post(a[0], p)),
    (
        "POST",
        re.compile(r"/api/runs/(\d+)/findings/([^/]+)/dismiss"),
        lambda s, a, p: s.dismiss(a[0], a[1], p),
    ),
    (
        "POST",
        re.compile(r"/api/runs/(\d+)/findings/([^/]+)/close"),
        lambda s, a, p: s.dismiss(a[0], a[1], p, close=True),
    ),
    (
        "POST",
        re.compile(r"/api/runs/(\d+)/findings/([^/]+)/reopen"),
        lambda s, a, p: s.reopen(a[0], a[1]),
    ),
    (
        "POST",
        re.compile(r"/api/runs/(\d+)/findings/([^/]+)/note"),
        lambda s, a, p: s.note(a[0], a[1], p),
    ),
]


class UIServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address: tuple[str, int], service: Service, token: str) -> None:
        self.service = service
        self.token = token
        super().__init__(address, _RequestHandler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    def url(self) -> str:
        """The page's address, token included, ready to open in a browser."""
        return f"http://127.0.0.1:{self.port}/?token={self.token}"

    def allowed_origins(self) -> frozenset[str]:
        return frozenset(
            f"http://{host}:{self.port}" for host in ("127.0.0.1", "localhost", "[::1]")
        )

    def handle_error(self, request: Any, client_address: Any) -> None:
        # A browser closing a tab resets its connections; that is not a fault.
        if isinstance(sys.exc_info()[1], _CLIENT_DISCONNECTS):
            return
        super().handle_error(request, client_address)


class _RequestHandler(BaseHTTPRequestHandler):
    server_version = "comitia-ui"
    protocol_version = "HTTP/1.1"

    @property
    def ui(self) -> UIServer:
        server = self.server
        assert isinstance(server, UIServer)
        return server

    def log_message(self, format: str, *args: Any) -> None:
        return

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path.rstrip("/") or "/"
        if route == "/" or route.startswith("/assets/"):
            if self._same_origin():
                self._static("index.html" if route == "/" else route[len("/assets/") :])
            return
        self._api("GET", parsed)

    def do_POST(self) -> None:
        self._api("POST", urlparse(self.path))

    def do_PUT(self) -> None:
        self._api("PUT", urlparse(self.path))

    def do_DELETE(self) -> None:
        self._api("DELETE", urlparse(self.path))

    # -- the API ---------------------------------------------------------------------

    def _api(self, method: str, parsed: Any) -> None:
        query = parse_qs(parsed.query)
        if not self._authorized(query):
            return
        route = parsed.path.rstrip("/")
        try:
            if method == "GET":
                payload: dict[str, Any] = {key: values[0] for key, values in query.items()}
            else:
                payload = self._read_json()
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        for wanted, pattern, handler in _ROUTES:
            match = pattern.fullmatch(route)
            if wanted != method or match is None:
                continue
            arguments = tuple(unquote(group) for group in match.groups())
            try:
                result = handler(self.ui.service, arguments, payload)
                if method == "GET" and route.startswith(("/api/runs", "/api/compare/")):
                    self._run_response(route, arguments, result)
                else:
                    self._json(HTTPStatus.OK, result)
            except _CLIENT_DISCONNECTS:
                self.close_connection = True
                return
            except ApiError as exc:
                self._json(HTTPStatus(exc.status), {"error": str(exc)})
            except Exception as exc:
                # Do not log paths, tokens, prompts or exception text.
                print(f"comitia ui: {method} failed ({type(exc).__name__})", file=sys.stderr)
                self._json(
                    HTTPStatus.INTERNAL_SERVER_ERROR,
                    {"error": "Unable to read or update the project."},
                )
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def _run_response(self, route: str, arguments: tuple[str, ...], data: dict[str, Any]) -> None:
        """Serialize first, then keep the verified audience through the socket write."""
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        owner = ("owner", None)
        expected: dict[int, tuple[str, str | None]] = {}
        if route == "/api/runs":
            expected = control.history_audiences(data["runs"])
        elif route.startswith("/api/compare/"):
            expected = dict.fromkeys(map(int, arguments), owner)
        else:
            expected[int(arguments[0])] = (
                data.get("turn_state", "owner"),
                (data.get("pending") or {}).get("id"),
            )

        try:
            with control.publication(self.ui.service.root, expected):
                # A reader that stops draining the socket must not stall a handoff.
                previous = self.connection.gettimeout()
                self.connection.settimeout(5)
                try:
                    self._bytes(HTTPStatus.OK, body, "application/json; charset=utf-8")
                finally:
                    self.connection.settimeout(previous)
        except control.ControlError as exc:
            raise ApiError(409, str(exc)) from None

    def _same_origin(self) -> bool:
        host = self.headers.get("Host", "")
        hostname = host.rsplit(":", 1)[0].strip("[]") if host else ""
        if hostname not in _LOOPBACK_HOSTS:
            self._json(HTTPStatus.FORBIDDEN, {"error": "invalid host"})
            return False
        origin = self.headers.get("Origin")
        if origin is not None and origin not in self.ui.allowed_origins():
            self._json(HTTPStatus.FORBIDDEN, {"error": "cross-origin request refused"})
            return False
        return True

    def _authorized(self, query: dict[str, list[str]]) -> bool:
        if not self._same_origin():
            return False
        supplied = self.headers.get(TOKEN_HEADER) or next(iter(query.get("token", [])), "")
        if not secrets.compare_digest(supplied.encode(), self.ui.token.encode()):
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "invalid or missing token"})
            return False
        return True

    def _read_json(self) -> dict[str, Any]:
        raw = self.headers.get("Content-Length")
        length = int(raw) if raw and raw.isdigit() else 0
        if length > MAX_BODY_BYTES:
            raise ValueError("request body too large")
        if length == 0:
            return {}
        try:
            decoded = json.loads(self.rfile.read(length))
        except json.JSONDecodeError as exc:
            raise ValueError(f"malformed JSON body: {exc.msg}") from None
        if not isinstance(decoded, dict):
            raise ValueError("request body must be a JSON object")
        return decoded

    # -- answers ---------------------------------------------------------------------

    def _static(self, relative: str) -> None:
        if relative == "icons.js":
            self._bytes(HTTPStatus.OK, api.icons_script(), "text/javascript")
            return
        asset = _STATIC_ASSETS.get(relative)
        if asset is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        path, content_type = asset
        if path.is_symlink() or not path.is_file():
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        self._bytes(HTTPStatus.OK, path.read_bytes(), content_type)

    def _json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._bytes(status, body, "application/json; charset=utf-8")

    def _bytes(self, status: HTTPStatus, body: bytes, content_type: str) -> None:
        if content_type.startswith("text/") and "charset" not in content_type:
            content_type += "; charset=utf-8"
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        # Never cached: a stale shell after a restart would hold a dead token.
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
        )
        self.end_headers()
        self.wfile.write(body)


def serve(service: Service, *, port: int = 0, token: str | None = None) -> UIServer:
    """A server for the page, bound to loopback; ``port=0`` takes any free port."""
    return UIServer(("127.0.0.1", port), service, token or secrets.token_urlsafe(32))
