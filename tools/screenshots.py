"""Retakes the README's screenshots of the project editor (each tab) and the phone remote, in light
and dark:
python3 tools/screenshots.py docs/images

Builds a demo project (generic room names, source icons drawn here), runs `mrc88 ui` on it
and `mrc88 remote --dry-run` against the simulator, and photographs the pages in headless
Chrome through its DevTools protocol. Needs Google Chrome or Chromium; set CHROME to its path
if it isn't found. Nothing here touches a serial port or anything outside a temporary folder.

The page details the shots depend on are the selectors and constants below; update them when
the pages are redesigned.
"""
from __future__ import annotations

import base64
import binascii
import concurrent.futures
import json
import os
import queue
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from mrc88 import icons  # noqa: E402  (needs ROOT on sys.path)
from mrc88.ddp import write_ddp  # noqa: E402

EDITOR_SIZE, REMOTE_SIZE = (1280, 640), (390, 844)  # CSS pixels; shots are taken at 2x
SCALE = 2
STARTUP_SECONDS, SETTLE_SECONDS = 15.0, 3.0
PARALLEL_SHOTS = 3  # each is its own headless Chrome

ROOMS = ["Kitchen", "Family room", "Living room", "Office", "Deck", "Primary bedroom", "Guest room", "Garage"]
SOURCES = ["MUSIC", "RADIO", "TV", "CD", "GAME", "PHONO", "AUX", "DVD"]
REMOTE_ZONES = 6  # the remote shows the first six rooms and the first four sources
REMOTE_SOURCES = 4
# Zone -> state the remote shows: on, source, volume, mute. The rest stay off.
REMOTE_STATE = {1: (1, 22, False), 2: (1, 18, False), 4: (3, 14, True), 5: (2, 26, False)}

# The editor: the file line to show instead of the temporary path, and which page and key to select.
EDITOR_FILES = "my-house/project.toml (base my-house.ddp)"
EDITOR_SCRIPT = f"""
document.getElementById("files").textContent = {json.dumps(EDITOR_FILES)};
document.querySelectorAll("#page-list li")[1].click();
const key = [...document.querySelectorAll("#keypad-face .key")]
  .find((shape) => shape.querySelector("title").textContent.startsWith("POWER"));
if (!key) throw new Error("no POWER key on the page");
key.dispatchEvent(new MouseEvent("click", {{bubbles: true}}));
"""


def editor_tab(tab: str) -> str:
    return EDITOR_SCRIPT + f'document.querySelector("nav [data-tab={tab}]").click();\n'


# The remote: open the first zone's tone controls.
REMOTE_SCRIPT = 'document.querySelector(".zone .tone").open = true;'

# File -> (page, colour scheme, script). The README shows these.
SHOTS = {
    "editor-keypad.png": ("editor", "light", EDITOR_SCRIPT),
    "editor-keypad-dark.png": ("editor", "dark", EDITOR_SCRIPT),
    "editor-commands.png": ("editor", "light", editor_tab("commands")),
    "editor-zones.png": ("editor", "light", editor_tab("zones")),
    "editor-icons.png": ("editor", "light", editor_tab("icons")),
    "phone-remote.png": ("remote", "light", REMOTE_SCRIPT),
    "phone-remote-dark.png": ("remote", "dark", REMOTE_SCRIPT),
}

ICON_WIDTH, ICON_HEIGHT = 31, 9
FONT = {  # 5 x 7 capitals, enough for SOURCES
    "A": "01110 10001 10001 11111 10001 10001 10001", "C": "01110 10001 10000 10000 10000 10001 01110",
    "D": "11110 10001 10001 10001 10001 10001 11110", "E": "11111 10000 10000 11110 10000 10000 11111",
    "G": "01110 10001 10000 10111 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "11111 00100 00100 00100 00100 00100 11111", "M": "10001 11011 10101 10101 10001 10001 10001",
    "N": "10001 11001 10101 10011 10001 10001 10001", "O": "01110 10001 10001 10001 10001 10001 01110",
    "P": "11110 10001 10001 11110 10000 10000 10000", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "X": "10001 10001 01010 00100 01010 10001 10001",
}

# Dragon project pieces, in the layout the tests' EDIT_PROJECT uses.
KEY_POWER, KEY_MUTE, KEY_FIRST_SOURCE = 13, 15, 3
HOME_PAGE = 2
ROUTE = ('<RoutingInfo Type="{}" RS232SystemPort="0" EventInputMapping="0" OverrideMonitorLockout="0" '
         'OverridePriorityLockout="0" iPortEnabled="0" iPortID="1">{}</RoutingInfo>')


def icon_rows(word: str) -> list[list[bool]]:
    """`word` centred in a blank source icon."""
    glyphs = [FONT[ch].split() for ch in word]
    width = 6 * len(glyphs) - 1
    left = (ICON_WIDTH - width) // 2
    rows = [[False] * ICON_WIDTH for _ in range(ICON_HEIGHT)]
    for n, glyph in enumerate(glyphs):
        for y, line in enumerate(glyph):
            for x, bit in enumerate(line):
                rows[1 + y][left + 6 * n + x] = bit == "1"
    return rows


def dragon_data(data: bytes) -> str:
    text = binascii.b2a_base64(data, newline=False).decode()
    lines = "\n".join(text[i : i + 72] for i in range(0, len(text), 72))
    return (f'<Data xmlns:dt="urn:schemas-microsoft-com:datatypes" dt:dt="bin.base64" '
            f'Length="{len(data)}">{lines}</Data>')


def amp(name: str, code: int, *params: int, route: int = 3, outputs: str = '<Output Value="1"/>') -> str:
    parameters = "".join(
        f'<Parameter xmlns:dt="urn:schemas-microsoft-com:datatypes" dt:dt="i4">{v}</Parameter>' for v in params)
    output_list = f"<OutputList>{outputs}</OutputList>" if outputs else "<OutputList/>"
    return (f'<Command Type="6" AutoFillId="" Name="{name}" Brand="Xantech" Component="MRC88" Default="1" '
            f'AmpCmd="{code}">{ROUTE.format(route, output_list)}{parameters}</Command>')


def demo_project() -> bytes:
    """A format-2 project: eight rooms, zone 1 with a keypad whose home page has eight source
    keys (each with an icon, turning the zone on and opening that source's page), and source
    pages with POWER (tap toggles, hold turns everything off) and MUTE."""
    items, pages = [], []
    for n, word in enumerate(SOURCES, 1):
        source_item, icon_item, page = 100 + n, 200 + n, HOME_PAGE + n
        press = amp("Pwr On", 0, 1) + amp(f"Select Source {n}", 14, n)
        items.append(
            f'<Item ID="{source_item}" Key="{KEY_FIRST_SOURCE + n - 1}" Name="Source {n}"><GTL><Item ID="0" Key="0">'
            f'<Macro Key="1">{press}</Macro><PageContext RefID="{page}"/></Item></GTL>'
            f'<IconList><GTLView RefID="{icon_item}"/></IconList></Item>'
            f'<Item ID="{icon_item}" Key="0" Static="1"><Graphic ID="{n}"><ImageData>'
            f'{dragon_data(icons.icon_png(icon_rows(word)))}</ImageData></Graphic></Item>')
        pages.append(f'<Item ID="{page}" Key="{page}" IncludeUniversal="1" Name=""><GTLView RefID="301"/>'
                     f'<GTLView RefID="302"/></Item>')
    items.append(f'<Item ID="301" Key="{KEY_POWER}" Name="Power"><GTL><Item ID="0" Key="0">'
                 f'<Macro Key="1">{amp("Toggle Pwr", 1)}</Macro>'
                 f'<Macro Key="2">{amp("Pwr off All Zones", 25, route=0, outputs="")}</Macro></Item></GTL></Item>')
    items.append(f'<Item ID="302" Key="{KEY_MUTE}" Name="Mute"><GTL><Item ID="0" Key="0">'
                 f'<Macro Key="1">{amp("Toggle Mute", 16)}</Macro></Item></GTL></Item>')
    home = "".join(f'<GTLView RefID="{100 + n}"/>' for n in range(1, len(SOURCES) + 1))
    zone = '<Zone Key="{}" Name="{}" PagingAction="0" PreampVolume="0" IrLoopBackEnabled="0">{}</Zone>'
    keypad = f'<Keypad Address="3"><UniversalPage><PageContext RefID="{HOME_PAGE}"/></UniversalPage></Keypad>'
    zones = "".join(zone.format(z, room, keypad if z == 1 else "") for z, room in enumerate(ROOMS, 1))
    xml = ('<?xml version="1.0"?>\n<DragonDropIR Version="2" DragonVersion="2.3.32.0"><Project Type="9"><Library>'
           f'<GTLView>{"".join(items)}</GTLView><PageContext><Item ID="{HOME_PAGE}" Key="{HOME_PAGE}" Name="">'
           f'{home}</Item>{"".join(pages)}</PageContext></Library>{zones}'
           '<Options><ZoneLinking/></Options></Project></DragonDropIR>\n')
    # Saved as Dragon lays it out, so the editor shows no layout change against it.
    return write_ddp(ET.fromstring(xml))


def remote_names() -> str:
    zones = "".join(f'{z} = "{room}"\n' for z, room in enumerate(ROOMS[:REMOTE_ZONES], 1))
    sources = "".join(f'{n} = "{word.title()}"\n' for n, word in enumerate(SOURCES[:REMOTE_SOURCES], 1))
    return f"[zones]\n{zones}\n[sources]\n{sources}"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def start(args: list[str], cwd: Path, pattern: str) -> tuple[subprocess.Popen[str], str]:
    """Runs `python3 -m mrc88 ARGS` and waits for the URL it prints."""
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen([sys.executable, "-m", "mrc88", *args], cwd=cwd, env=env, text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    # A thread reads the output, so a server that never prints its address can't block past the
    # deadline, and one that keeps logging never blocks on a full pipe.
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    deadline = time.monotonic() + STARTUP_SECONDS
    seen: list[str] = []
    while (left := deadline - time.monotonic()) > 0:
        try:
            line = lines.get(timeout=left)
        except queue.Empty:
            break
        if line is None:
            break
        seen.append(line)
        if match := re.search(pattern, line):
            return proc, match.group(0)
    proc.kill()
    proc.wait()
    raise RuntimeError(f"mrc88 {args[0]} did not print its address:\n{''.join(seen)}")


def chrome_path() -> str:
    candidates = [os.environ.get("CHROME", ""), "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
                  *(shutil.which(name) or "" for name in ("google-chrome", "chromium", "chromium-browser"))]
    for path in candidates:
        if path and Path(path).exists():
            return path
    raise RuntimeError("Chrome not found; set CHROME to its path")


class DevTools:
    """Just enough of a WebSocket client to send DevTools commands to one page."""

    def __init__(self, port: int) -> None:
        tabs = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json"))
        url = next(tab for tab in tabs if tab["type"] == "page")["webSocketDebuggerUrl"]
        self.sock = socket.create_connection(("127.0.0.1", port))
        key = base64.b64encode(os.urandom(16)).decode()
        path = url.split(str(port), 1)[1]
        self.sock.sendall(f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
                          f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
                          .encode())
        self.buffer = b""
        while b"\r\n\r\n" not in self.buffer:
            self.buffer += self.sock.recv(4096)
        status, self.buffer = self.buffer.split(b"\r\n\r\n", 1)
        if b" 101 " not in status.split(b"\r\n", 1)[0]:
            raise RuntimeError(f"DevTools refused the connection: {status[:80]!r}")
        self.ids: Iterator[int] = iter(range(1, 1 << 30))

    def _read(self, n: int) -> bytes:
        while len(self.buffer) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("DevTools closed the connection")
            self.buffer += chunk
        data, self.buffer = self.buffer[:n], self.buffer[n:]
        return data

    def _send(self, message: dict[str, object]) -> None:
        data, mask = json.dumps(message).encode(), os.urandom(4)
        if len(data) < 126:
            header = struct.pack(">BB", 0x81, 0x80 | len(data))
        elif len(data) < 1 << 16:
            header = struct.pack(">BBH", 0x81, 0x80 | 126, len(data))
        else:
            header = struct.pack(">BBQ", 0x81, 0x80 | 127, len(data))
        self.sock.sendall(header + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _receive(self) -> dict[str, object]:
        message = b""
        while True:
            first, second = self._read(2)
            length = second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read(8))[0]
            message += self._read(length)
            if first & 0x80:
                return json.loads(message)

    def call(self, method: str, **params: object) -> dict[str, object]:
        number = next(self.ids)
        self._send({"id": number, "method": method, "params": params})
        while True:
            reply = self._receive()
            if reply.get("id") != number:
                continue
            if "error" in reply:
                raise RuntimeError(f"{method}: {reply['error']}")
            return reply.get("result", {})  # type: ignore[return-value]  (JSON object)


def screenshot(chrome: str, url: str, size: tuple[int, int], out: Path, *, mobile: bool, scheme: str,
               script: str = "") -> None:
    port = free_port()
    with tempfile.TemporaryDirectory() as profile:
        proc = subprocess.Popen([chrome, "--headless=new", f"--remote-debugging-port={port}",
                                 f"--user-data-dir={profile}", "--no-first-run", "--disable-gpu",
                                 "--hide-scrollbars", "about:blank"],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + STARTUP_SECONDS
            while True:
                try:
                    tools = DevTools(port)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.2)
            width, height = size
            tools.call("Emulation.setDeviceMetricsOverride", width=width, height=height,
                       deviceScaleFactor=SCALE, mobile=mobile)
            tools.call("Emulation.setTouchEmulationEnabled", enabled=mobile)
            tools.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": scheme}])
            tools.call("Page.navigate", url=url)
            time.sleep(SETTLE_SECONDS)
            if script:
                result = tools.call("Runtime.evaluate", expression=script)
                if "exceptionDetails" in result:
                    raise RuntimeError(f"page script failed: {result['exceptionDetails']}")
                time.sleep(1)
            png = tools.call("Page.captureScreenshot", format="png")["data"]
            out.write_bytes(base64.b64decode(str(png)))
        finally:
            proc.terminate()
            proc.wait()


def set_remote_state(url: str) -> None:
    base, token = url.split("#", 1)
    for zone, (source, volume, mute) in REMOTE_STATE.items():
        for body in ({"power": True}, {"source": source, "volume": volume, "mute": mute}):
            request = urllib.request.Request(f"{base}api/zones/{zone}", data=json.dumps(body).encode(), method="POST",
                                             headers={"X-MRC88-Token": token, "Content-Type": "application/json"})
            urllib.request.urlopen(request).read()


def main(out_dir: Path) -> None:
    chrome = chrome_path()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        (work / "my-house.ddp").write_bytes(demo_project())
        (work / "remote.toml").write_text(remote_names())
        project = work / "my-house" / "project.toml"
        servers = []
        try:
            export, _ = start(["export", "my-house.ddp", "--out", "my-house"], work, r"Wrote .*project\.toml")
            export.wait()
            ui, editor_url = start(["ui", str(project), "--no-browser", "--http-port", str(free_port())],
                                   work, r"http://127\.0\.0\.1:\d+/#\S+")
            servers.append(ui)
            remote, remote_url = start(["remote", "--dry-run", "--names", "remote.toml", "--project", str(project),
                                        "--listen", "127.0.0.1", "--http-port", str(free_port()),
                                        "--token-file", str(work / "token")],
                                       work, r"http://127\.0\.0\.1:\d+/#\S+")
            servers.append(remote)
            set_remote_state(remote_url)
            pages = {"editor": (editor_url, EDITOR_SIZE, False), "remote": (remote_url, REMOTE_SIZE, True)}
            with concurrent.futures.ThreadPoolExecutor(PARALLEL_SHOTS) as pool:
                shots = [
                    pool.submit(screenshot, chrome, pages[page][0], pages[page][1], out_dir / name,
                                mobile=pages[page][2], scheme=scheme, script=script)
                    for name, (page, scheme, script) in SHOTS.items()
                ]
                for shot in shots:
                    shot.result()
        finally:
            for server in servers:
                server.terminate()
                server.wait()
    print(f"Wrote {', '.join(SHOTS)} to {out_dir}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    main(Path(sys.argv[1]))
