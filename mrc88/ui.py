"""`mrc88 ui`: a browser editor for a project.toml, served on this machine only.

The server reads the TOML again for every request, so the page shows the file as it is now. A
save sends the page's settings back; they pass the same checks as `apply`, then replace the
TOML in export's layout, unless the file changed since the page read it.
It listens on 127.0.0.1, answers only requests addressed to that host and port, and serves
project data only with the random token from the URL it prints. Static files come from
`static/` beside this module and are plain HTML, CSS and JavaScript (no build step, no CDN).
"""
from __future__ import annotations

import base64
import difflib
import hashlib
import json
import logging
import os
import secrets
import tempfile
import threading
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .ddp import DdpError
from .icons import ICON_HEIGHT, ICON_WIDTH, LIT, UNLIT, icon_png, pixel_rows
from .projectfile import (
    EDITABLE, KEY_NAMES, MACROS, PREAMP_TYPES, ROUTES, ProjectFileError, parse_settings, render_toml,
    view_with_settings,
)

log = logging.getLogger(__name__)

LOCALHOST = "127.0.0.1"
TOKEN_HEADER = "X-MRC88-Token"
MAX_BODY = 16 * 1024 * 1024
EDITED_KEYS = ("links", "zones", "commands", "buttons")  # what a save may replace
PROJECT_PATH = "/api/project"  # GET reads the project, POST saves it
PREVIEW_PATH = "/api/project/preview"  # POST: what a save would write, written nowhere
STATIC_DIR = Path(__file__).parent / "static"
STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/common.css": ("common.css", "text/css; charset=utf-8"),
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


class UiServer(ThreadingHTTPServer):
    """Serves one project.toml to the browser on 127.0.0.1."""

    daemon_threads = True

    def __init__(self, project: Path, port: int = 0) -> None:
        super().__init__((LOCALHOST, port), _Handler)
        self.project = project
        self.token = secrets.token_urlsafe(24)
        self.saving = threading.Lock()

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        """The page's address. The token is in the fragment, which browsers never send."""
        return f"http://{LOCALHOST}:{self.port}/#{self.token}"

    def hosts(self) -> set[str]:
        return {f"{LOCALHOST}:{self.port}", f"localhost:{self.port}"}


class SaveConflictError(Exception):
    """The TOML changed on disk after the page read it."""


def version_of(text: bytes) -> str:
    return hashlib.sha256(text).hexdigest()


def project_payload(path: Path) -> dict[str, object]:
    """Everything the page shows, as JSON-ready data."""
    text = path.read_bytes()
    view, applied = view_with_settings(parse_settings(text, str(path)), path.parent)
    return {
        "project": str(path),
        "name": applied.base.stem,  # Dragon names a project after its .ddp file
        "version": version_of(text),
        "editable": sorted(EDITABLE),
        "routes": list(ROUTES),
        "preamps": list(PREAMP_TYPES),
        "base": str(applied.base),
        "changes": applied.changes,
        "keys": {str(key): name for key, name in KEY_NAMES.items()},
        "links": view.links,
        "zones": view.zones,
        "commands": view.commands,
        "pages": [asdict(page) for page in view.pages],
        "buttons": {view_id: asdict(button) for view_id, button in view.buttons.items()},
        "icons": {
            view_id: {
                "path": icon.path,
                "keys": icon.keys,
                "image": "data:image/png;base64," + base64.b64encode(icon.image).decode(),
                "pixels": pixel_rows(icon.image),
            }
            for view_id, icon in view.icons.items()
        },
    }


def _drawn_icons(edits: dict) -> dict[str, list[list[bool]]]:
    """The icons the page drew, by view ID, as rows of lit pixels."""
    icons = edits.get("icons", {})
    if not isinstance(icons, dict):
        raise ProjectFileError("icons must be an object")
    drawn = {}
    for view_id, entry in icons.items():
        rows = entry.get("pixels") if isinstance(entry, dict) else None
        if not (isinstance(rows, list) and len(rows) == ICON_HEIGHT and all(
            isinstance(row, str) and len(row) == ICON_WIDTH and set(row) <= {LIT, UNLIT} for row in rows
        )):
            raise ProjectFileError(f"icon {view_id}: pixels must be {ICON_HEIGHT} rows of {ICON_WIDTH} '#' or '.'")
        drawn[view_id] = [[c == LIT for c in row] for row in rows]
    return drawn


def save_project(path: Path, edits: object) -> None:
    """Replace the TOML's links, zones, commands and buttons with the page's, and redraw the
    icons it sends, after the checks `apply` makes. Everything is checked before anything is
    written. `edits["version"]` must be the version of the file the page read."""
    toml, files = planned_save(path, edits)
    for target, image in files.items():
        target.parent.mkdir(parents=True, exist_ok=True)
        _replace(target, image)
    _replace(path, toml)


def preview_save(path: Path, edits: object) -> dict[str, object]:
    """What `save_project` would write, without writing it: a unified diff of the TOML against
    the file on disk, and the icon files it would redraw (relative to the TOML's folder)."""
    toml, files = planned_save(path, edits)
    before = path.read_text(encoding="utf-8").splitlines(keepends=True)
    after = toml.decode("utf-8").splitlines(keepends=True)
    folder = path.parent.resolve()
    return {
        "diff": "".join(difflib.unified_diff(before, after, f"{path.name} (on disk)", f"{path.name} (after saving)")),
        "icons": sorted(str(target.relative_to(folder)) for target in files),
    }


def planned_save(path: Path, edits: object) -> tuple[bytes, dict[Path, bytes]]:
    """The checks of `save_project`, and what it would write: the TOML, and icon PNGs by path."""
    if not isinstance(edits, dict):
        raise ProjectFileError("expected a JSON object")
    text = path.read_bytes()
    if edits.get("version") != version_of(text):
        raise SaveConflictError(f"{path} changed since the page read it; reload to see the change")
    settings = parse_settings(text, str(path))
    settings.update({key: edits[key] for key in EDITED_KEYS if key in edits})
    if isinstance(settings.get("buttons"), dict):  # the page sends each button's key too
        settings["buttons"] = {
            view_id: {kind: entry[kind] for kind in MACROS if kind in entry} if isinstance(entry, dict) else entry
            for view_id, entry in settings["buttons"].items()
        }
    drawn = _drawn_icons(edits)
    view, _ = view_with_settings(settings, path.parent)
    images = {}
    for view_id, lit in drawn.items():
        if view_id not in view.icons:
            raise ProjectFileError(f"the base project has no icon {view_id}")
        if pixel_rows(view.icons[view_id].image) == ["".join(LIT if on else UNLIT for on in row) for row in lit]:
            continue  # unchanged: keep the PNG as it is, Dragon's own bytes included
        images[view_id] = icon_png(lit)
        settings.setdefault("icons", {})[view_id] = {"image": view.icons[view_id].path}
    files = {}
    for view_id, image in images.items():
        target = (path.parent / view.icons[view_id].path).resolve()
        if not target.is_relative_to(path.parent.resolve()):
            raise ProjectFileError(f"icon {view_id}: {view.icons[view_id].path} is outside the project's folder")
        files[target] = image
    if images:
        view, _ = view_with_settings(settings, path.parent, images)
    return render_toml(view, settings["base"]).encode(), files


def _replace(path: Path, data: bytes) -> None:
    """Write beside the file, then rename: an interrupted write leaves the old file whole. The
    file keeps its permissions; a new one gets the usual ones (mkstemp's are owner-only)."""
    try:
        mode = path.stat().st_mode & 0o7777
    except FileNotFoundError:
        mode = 0o666 & ~_umask()
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as out:
            out.write(data)
        Path(temporary).chmod(mode)
        Path(temporary).replace(path)
    finally:
        Path(temporary).unlink(missing_ok=True)  # gone after a successful rename


def _umask() -> int:
    mask = os.umask(0)  # reading the umask means setting it; put it straight back
    os.umask(mask)
    return mask


class _Handler(BaseHTTPRequestHandler):
    server: UiServer

    def do_GET(self) -> None:
        path = self._checked_path(api=False)
        if path is None:
            return
        if path in STATIC:
            name, content_type = STATIC[path]
            self._send(HTTPStatus.OK, content_type, (STATIC_DIR / name).read_bytes())
            return
        if path != PROJECT_PATH:
            self._send_error(HTTPStatus.NOT_FOUND, "not found")
            return
        if self._token_ok():
            self._send_project()

    def do_POST(self) -> None:
        path = self._checked_path(api=True)
        if path is None or not self._token_ok():
            return
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self._send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send JSON")
            return
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
            return
        if not 0 <= length <= MAX_BODY:
            self._send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too large")
            return
        try:
            edits = json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, f"not JSON: {exc}")
            return
        if path == PREVIEW_PATH:
            try:
                with self.server.saving:  # a save between the checks and the diff would skew it
                    preview = preview_save(self.server.project, edits)
            except SaveConflictError as exc:
                self._send_error(HTTPStatus.CONFLICT, str(exc))
            except (ProjectFileError, DdpError, OSError, UnicodeDecodeError) as exc:
                self._send_error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
            else:
                self._send_json(HTTPStatus.OK, preview)
            return
        with self.server.saving:
            try:
                save_project(self.server.project, edits)
            except SaveConflictError as exc:
                self._send_error(HTTPStatus.CONFLICT, str(exc))
                return
            except (ProjectFileError, DdpError, OSError) as exc:
                self._send_error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
                return
        log.info("Saved %s", self.server.project)
        self._send_project()

    def _checked_path(self, *, api: bool) -> str | None:
        """The request's path, or None after refusing a request addressed to another host."""
        if self.headers.get("Host") not in self.server.hosts():
            self._send_error(HTTPStatus.FORBIDDEN, "unexpected Host header")
            return None
        path = self.path.split("?", 1)[0]
        if api and path not in (PROJECT_PATH, PREVIEW_PATH):
            self._send_error(HTTPStatus.NOT_FOUND, "not found")
            return None
        return path

    def _token_ok(self) -> bool:
        if secrets.compare_digest(self.headers.get(TOKEN_HEADER, ""), self.server.token):
            return True
        self._send_error(HTTPStatus.FORBIDDEN, "missing or wrong token")
        return False

    def _send_project(self) -> None:
        try:
            payload = project_payload(self.server.project)
        except (ProjectFileError, DdpError, OSError) as exc:
            self._send_error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
            return
        self._send_json(HTTPStatus.OK, payload)

    def _send_json(self, status: HTTPStatus, payload: object) -> None:
        self._send(status, "application/json", json.dumps(payload).encode())

    def _send_error(self, status: HTTPStatus, message: str) -> None:
        self._send_json(status, {"error": message})

    def _send(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY_HEADERS.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        log.debug("%s %s", self.address_string(), format % args)
