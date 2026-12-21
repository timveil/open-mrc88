"""`mrc88 remote`: control every zone from a phone, through the rear COM PORT.

Serves a page and a small JSON API on the local network: read every zone, set a zone's
power, source, volume and mute, turn everything off. The page polls for state, so changes
made at a keypad show up within a couple of seconds.

Every API call needs the token from the URL the command prints; the page keeps it, so a
phone opens the URL once. Unlike `ui`, this listens beyond 127.0.0.1 and can't check the
Host header (phones reach it by IP or .local name), so the token is the guard: requests must
carry it in a header, which another site's page can't add without a CORS preflight this
server never approves. Keep it on the home network; use a VPN, not port forwarding, from
outside. Static files come from `static/remote/`, plus `static/common.css`, which the editor shares: plain
HTML, CSS and JavaScript.
"""
from __future__ import annotations

import json
import logging
import os
import re
import secrets
import socket
import threading
import tomllib
from dataclasses import asdict, dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .build import TIER2_FIRST_SOURCE_KEY
from .control import (
    BALANCE_CENTRE, BALANCE_MAX, SOURCES, TONE_FLAT, TONE_MAX, VOLUME_MAX, ZONES, ControlClient, ControlError,
)
from .ddp import Button, Project, parse_ddp
from .icons import LIT, pixel_rows
from .projectfile import apply_project

log = logging.getLogger(__name__)

DEFAULT_HTTP_PORT = 8088
DEFAULT_TOKEN_FILE = Path.home() / ".config" / "mrc88" / "remote-token"
TOKEN_HEADER = "X-MRC88-Token"
MAX_BODY = 4096
POLL_SECONDS = 2  # how often the page asks for state
STATIC_DIR = Path(__file__).parent / "static"
STATIC = {
    "/": ("remote/index.html", "text/html; charset=utf-8"),
    "/remote.js": ("remote/remote.js", "text/javascript; charset=utf-8"),
    "/remote.css": ("remote/remote.css", "text/css; charset=utf-8"),
    "/common.css": ("common.css", "text/css; charset=utf-8"),  # shared with `mrc88 ui`
}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
ZONE_PATH = re.compile(r"/api/zones/(\d+)")
SETTINGS = ("power", "source", "volume", "mute", "treble", "bass", "balance")  # applied in this order
LEVELS = ("source", "volume", "treble", "bass", "balance")  # the settings that take a number
TOPS = {"volume": VOLUME_MAX, "treble": TONE_MAX, "bass": TONE_MAX, "balance": BALANCE_MAX}  # each from 0


class RemoteConfigError(Exception):
    """remote.toml is malformed."""


@dataclass
class Names:
    """What the page calls the zones and sources, and which it shows: from remote.toml, since
    the unit doesn't report names. A missing [zones] or [sources] table means all 8, or the
    sources with a keypad icon when `icons` has any."""

    zones: dict[int, str] = field(default_factory=lambda: {z: f"Zone {z}" for z in ZONES})
    sources: dict[int, str] = field(default_factory=lambda: {s: f"Source {s}" for s in SOURCES})
    icons: dict[int, list[str] | None] = field(default_factory=dict)  # source -> pixel rows


def load_source_icons(path: Path) -> dict[int, list[str] | None]:
    """Each source's keypad icon in a .ddp or project.toml, by source number, from the zones'
    universal pages (the first zone that has one wins). None for an icon that can't be read.
    Blank icons are left out: a project blanks the sources it doesn't use."""
    project = parse_ddp(apply_project(path).ddp if path.suffix == ".toml" else path.read_bytes())
    icons: dict[int, list[str] | None] = {}
    for button in _source_buttons(project):
        source = button.key - TIER2_FIRST_SOURCE_KEY + 1
        if source not in SOURCES or icons.get(source) or not button.icons:
            continue
        rows = _icon_rows(project, button.icons[0])  # the keypads use only the first
        if rows is None:
            log.warning("%s: source %d's icon can't be read; showing its name instead", path, source)
            icons[source] = None
        elif any(LIT in row for row in rows):
            icons[source] = rows
    return dict(sorted(icons.items()))


def _source_buttons(project: Project) -> list[Button]:
    """The buttons on each zone's universal page, once each. Other pages reuse their keys."""
    page_ids = [zone.keypad.universal_page for zone in project.zones if zone.keypad]
    button_ids = [b for page_id in page_ids if page_id in project.pages for b in project.pages[page_id].button_ids]
    return [project.buttons[b] for b in dict.fromkeys(button_ids) if b in project.buttons]


def _icon_rows(project: Project, icon: int) -> list[str] | None:
    view = project.buttons.get(icon)
    if view is None:
        return None
    image = view.inline_image
    if image is None and view.graphic_ids:
        image = (project.images or {}).get(view.graphic_ids[0])
    return pixel_rows(image) if image else None


def load_names(path: Path | None, icons: dict[int, list[str] | None] | None = None) -> Names:
    names = Names(icons=icons or {})
    if names.icons:
        names.sources = {s: f"Source {s}" for s in names.icons}
    if path is None:
        return names
    try:
        settings = tomllib.loads(path.read_text())
    except tomllib.TOMLDecodeError as exc:
        raise RemoteConfigError(f"{path}: {exc}") from None
    unknown = set(settings) - {"zones", "sources"}
    if unknown:
        raise RemoteConfigError(f"{path}: unknown keys {', '.join(sorted(unknown))}; expected [zones] and [sources]")
    for table, numbers in (("zones", ZONES), ("sources", SOURCES)):
        if table in settings:
            setattr(names, table, _numbered_names(path, table, settings[table], numbers))
    return names


def _numbered_names(path: Path, table: str, entries: object, numbers: range) -> dict[int, str]:
    if not isinstance(entries, dict) or not entries:
        raise RemoteConfigError(f"{path}: [{table}] must list at least one, e.g. 1 = \"Kitchen\"")
    named = {}
    for key, name in entries.items():
        if not (key.isdigit() and int(key) in numbers):
            raise RemoteConfigError(f"{path}: [{table}] {key}: must be {numbers[0]}-{numbers[-1]}")
        if not (isinstance(name, str) and name.strip()):
            raise RemoteConfigError(f"{path}: [{table}] {key}: the name must be text")
        named[int(key)] = name.strip()
    return dict(sorted(named.items()))


def load_token(path: Path) -> str:
    """The token in `path`, made (owner-only) the first time, so saved phone links keep working."""
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(24)
    handle = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(handle, "w") as out:
        out.write(token + "\n")
    return token


class RemoteServer(ThreadingHTTPServer):
    """Serves the phone page and the API for one ControlClient."""

    daemon_threads = True

    def __init__(self, client: ControlClient, names: Names, token: str, host: str = "", port: int = 0) -> None:
        super().__init__((host, port), _Handler)
        self.client = client
        self.names = names
        self.token = token
        # One change at a time, so a change still being sent can't turn a zone on after all off.
        self._changing = threading.Lock()

    @property
    def port(self) -> int:
        return self.server_address[1]

    def url(self, host: str) -> str:
        """The address to open on a phone. The token is in the fragment, which browsers never send."""
        return f"http://{host}:{self.port}/#{self.token}"

    def state(self) -> dict[str, object]:
        zones = self.client.zones
        return {
            "version": self.client.version,
            "poll": POLL_SECONDS,
            "volumeMax": VOLUME_MAX,
            "toneMax": TONE_MAX,
            "toneFlat": TONE_FLAT,
            "balanceMax": BALANCE_MAX,
            "balanceCentre": BALANCE_CENTRE,
            "sources": [
                {"source": s, "name": name, "icon": self.names.icons.get(s)}
                for s, name in self.names.sources.items()
            ],
            "zones": [
                {"name": name, "available": z in zones, **(asdict(zones[z]) if z in zones else {"zone": z})}
                for z, name in self.names.zones.items()
            ],
        }

    def apply(self, zone: int, changes: object) -> None:
        """Set what `changes` names, power first. Raises ValueError for a bad request."""
        if not isinstance(changes, dict) or not changes:
            raise ValueError(f"send an object with any of {', '.join(SETTINGS)}")
        unknown = set(changes) - set(SETTINGS)
        if unknown:
            raise ValueError(f"unknown settings: {', '.join(sorted(unknown))}")
        for name in ("power", "mute"):
            if name in changes and not isinstance(changes[name], bool):
                raise ValueError(f"{name} must be true or false")
        for name in LEVELS:
            if name in changes and (isinstance(changes[name], bool) or not isinstance(changes[name], int)):
                raise ValueError(f"{name} must be a number")
        # Checked before anything is sent, so a bad value can't leave half a request applied.
        for name, top in TOPS.items():
            if name in changes and not 0 <= changes[name] <= top:
                raise ValueError(f"{name} must be 0-{top}")
        if "source" in changes and changes["source"] not in self.names.sources:
            raise ValueError(f"source {changes['source']} isn't one of this remote's")
        setters = {"power": self.client.set_power, "source": self.client.set_source,
                   "volume": self.client.set_volume, "mute": self.client.set_mute,
                   "treble": self.client.set_treble, "bass": self.client.set_bass,
                   "balance": self.client.set_balance}
        with self._changing:
            for name in SETTINGS:
                if name in changes:
                    setters[name](zone, changes[name])

    def all_off(self) -> None:
        with self._changing:
            self.client.all_off()


def phone_host(listen: str) -> str:
    """The name to put in the printed URL: the listen address, else this machine's .local name."""
    if listen not in ("", "0.0.0.0", "::"):
        return listen
    name = socket.gethostname()
    return name if "." in name else f"{name}.local"


class _Handler(BaseHTTPRequestHandler):
    server: RemoteServer

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path in STATIC:
            name, content_type = STATIC[path]
            self._send(HTTPStatus.OK, content_type, (STATIC_DIR / name).read_bytes())
            return
        if path != "/api/state":
            self._send_error(HTTPStatus.NOT_FOUND, "not found")
            return
        if self._token_ok():
            self._send_json(HTTPStatus.OK, self.server.state())

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        zone_match = ZONE_PATH.fullmatch(path)
        if path != "/api/all-off" and zone_match is None:
            self._send_error(HTTPStatus.NOT_FOUND, "not found")
            return
        if not self._token_ok():
            return
        changes = self._read_json()
        if changes is None:
            return
        try:
            if zone_match is None:
                self.server.all_off()
            else:
                zone = int(zone_match.group(1))
                if zone not in self.server.names.zones:
                    self._send_error(HTTPStatus.NOT_FOUND, f"no zone {zone} on this remote")
                    return
                self.server.apply(zone, changes)
        except ValueError as exc:
            self._send_error(HTTPStatus.UNPROCESSABLE_ENTITY, str(exc))
            return
        except ControlError as exc:
            log.warning("%s", exc)
            self._send_error(HTTPStatus.BAD_GATEWAY, f"the MRC88: {exc}")
            return
        self._send_json(HTTPStatus.OK, self.server.state())

    def _read_json(self) -> object | None:
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
            self._send_error(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "send JSON")
            return None
        try:
            length = int(self.headers.get("Content-Length", ""))
        except ValueError:
            self._send_error(HTTPStatus.LENGTH_REQUIRED, "Content-Length required")
            return None
        if not 0 <= length <= MAX_BODY:
            self._send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too large")
            return None
        try:
            return json.loads(self.rfile.read(length))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, f"not JSON: {exc}")
            return None

    def _token_ok(self) -> bool:
        if secrets.compare_digest(self.headers.get(TOKEN_HEADER, ""), self.server.token):
            return True
        self._send_error(HTTPStatus.FORBIDDEN, "missing or wrong token")
        return False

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
