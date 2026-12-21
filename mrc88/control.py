"""The RS-232 control protocol on the rear COM PORT (docs/mrc88-control-protocol.md).

`ControlClient` keeps the serial line open, sends one message at a time, and tracks every
zone's state from the `#zZS` status lines, whether they answer a query or arrive unasked
(`!ZA1+`). A background thread reads the line, so a change made at a keypad shows up
without anyone asking for it.
"""
from __future__ import annotations

import logging
import queue
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Protocol

from .errors import ProtocolError
from .ports import PROTOCOL_BAUD

log = logging.getLogger(__name__)
wire = logging.getLogger("mrc88.wire")

ZONES = range(1, 9)  # one unit; a linked second unit's 9-16 aren't handled
SOURCES = range(1, 9)
VOLUME_MAX = 38  # `!zVOn+` takes 0-38, 38 = 0 dB
# `!zTRn+` and `!zBSn+` take 0-14 in 2 dB steps, 7 flat [manual]; Dragon maps -14...14 dB onto it [code].
TONE_MAX, TONE_FLAT = 14, 7
# `!zBAn+` takes 0-63; 31 and 32 are both centre, and the reset value reads back as 32 [fw].
BALANCE_MAX, BALANCE_CENTRE = 63, 32
# Replies come straight back (the unit answers before it acts); 9600 baud is about 1 ms a byte.
REPLY_TIMEOUT = 2.0
READ_POLL = 0.5
# `OK` means accepted, not done: how long to keep asking until a zone reports the new setting.
SETTLE_TIMEOUT = 1.5
SETTLE_POLL = 0.1
# After power on, a source change or unmute the unit fades the volume in from 0 to where it was, and
# status lines report the steps on the way (seen on a real unit). How long to look past them.
FADE_SECONDS = 5.0
# `!ZPn+`: every zone's status line every n x 1.05 s, in case an activity report is missed.
RESYNC_SECONDS = 60
NOT_ANSWERING = "X"  # a zone on a linked unit that doesn't answer reads XXXXX (7:$B4AD)
STATUS_LINE = re.compile(r"#(\d+)ZS((?: [A-Z]{2}[0-9X]+)+)\+")
STATUS_FIELD = re.compile(r"([A-Z]{2})([0-9X]+)")
NOT_ENABLED_HINT = (
    "the unit didn't answer. Is the COM PORT set to the control protocol "
    "([ports] primary = \"control\" in project.toml, then upload), and the cable straight-through?"
)


class ControlError(Exception):
    """The unit answered ERROR, or didn't answer."""


class ControlPort(Protocol):
    def open(self, baud: int) -> None: ...
    def close(self) -> None: ...
    def write(self, data: bytes) -> None: ...
    def read_some(self, timeout: float) -> bytes: ...


@dataclass(frozen=True)
class ZoneState:
    """One zone, as its `#zZS` status line reports it (7:$BE5F)."""

    zone: int
    power: bool
    source: int
    volume: int
    mute: bool
    treble: int
    bass: int
    balance: int


def parse_status(line: str) -> tuple[int, ZoneState | None] | None:
    """A `#zZS …+` line as (zone, state); state is None when the zone isn't answering.
    None for any other line. Raises ControlError for a ZS line missing a field."""
    match = STATUS_LINE.fullmatch(line)
    if not match:
        return None
    zone = int(match.group(1))
    fields = dict(STATUS_FIELD.findall(match.group(2)))
    try:
        values = {name: fields[name] for name in ("PR", "SS", "VO", "MU", "TR", "BS", "BA")}
    except KeyError as exc:
        raise ControlError(f"status line without {exc.args[0]}: {line}") from None
    if any(NOT_ANSWERING in value for value in values.values()):
        return zone, None
    number = {name: int(value) for name, value in values.items()}
    return zone, ZoneState(
        zone=zone, power=bool(number["PR"]), source=number["SS"], volume=number["VO"],
        mute=bool(number["MU"]), treble=number["TR"], bass=number["BS"], balance=number["BA"],
    )


class ControlClient:
    """One connection to the rear COM PORT. Call `start`, then the setters; `zones` and
    `version` show the latest state, and `on_failure` hears when the line is lost."""

    def __init__(self, port: ControlPort) -> None:
        self.port = port
        self.on_failure: Callable[[Exception], None] | None = None
        self.failure: Exception | None = None
        self._zones: dict[int, ZoneState] = {}
        self._reports: dict[int, int] = {}  # status lines seen, by zone
        self._fades: dict[int, tuple[int, float]] = {}  # zone -> volume it is fading to, until when
        self._version = 0
        self._state = threading.Condition()
        self._sending = threading.Lock()  # replies don't say what they answer: one at a time
        self._replies: queue.Queue[str] = queue.Queue()
        self._stop = threading.Event()
        self._reader: threading.Thread | None = None

    # --- connection ---------------------------------------------------------------------

    def start(self) -> None:
        """Open the port, turn on activity reports and the periodic resync, read every zone."""
        self.port.open(PROTOCOL_BAUD)
        self._reader = threading.Thread(target=self._read_loop, name="mrc88-control", daemon=True)
        self._reader.start()
        try:
            reply = self.send("!ZA1+")
        except ControlError as exc:
            raise ControlError(f"{exc}: {NOT_ENABLED_HINT}") from None
        if reply != "OK":
            raise ControlError(f"!ZA1+ -> {reply}")
        self.command(f"!ZP{RESYNC_SECONDS}+")
        self.refresh(*ZONES)

    def close(self) -> None:
        self._stop.set()
        if self._reader is not None and self._reader is not threading.current_thread():
            self._reader.join()
        self.port.close()

    @property
    def zones(self) -> dict[int, ZoneState]:
        """The zones that answered, by number. A zone fading in shows the volume it is going to."""
        with self._state:
            return {zone: self._faded_in(state) for zone, state in self._zones.items()}

    @property
    def version(self) -> int:
        """Goes up on every status line: compare it to see whether anything changed."""
        with self._state:
            return self._version

    # --- messages -----------------------------------------------------------------------

    def send(self, message: str) -> str:
        """Send one message and return its reply line (without the CR)."""
        with self._sending:
            self._check_line()
            self._discard_replies()  # a late answer to an earlier message that timed out
            self._write(message)
            try:
                reply = self._replies.get(timeout=REPLY_TIMEOUT)
            except queue.Empty:
                self._check_line()
                raise ControlError(f"no reply to {message} after {REPLY_TIMEOUT:g}s") from None
        return reply

    def command(self, message: str) -> None:
        reply = self.send(message)
        if reply != "OK":
            raise ControlError(f"{message} -> {reply}")

    def refresh(self, *zones: int) -> None:
        """Ask for each zone's status line and wait for it."""
        for zone in zones:
            with self._sending:
                self._check_line()
                with self._state:
                    seen = self._reports.get(zone, 0)
                self._write(f"?{zone}ZS+")
                with self._state:
                    if not self._state.wait_for(
                        lambda z=zone, n=seen: self._reports.get(z, 0) > n or self.failure is not None,
                        REPLY_TIMEOUT,
                    ):
                        raise ControlError(f"no status line for zone {zone} after {REPLY_TIMEOUT:g}s")
                self._check_line()

    def set_power(self, zone: int, on: bool) -> None:
        self._check_zone(zone)
        volume = self._volume(zone)
        self.command(f"!{zone}PR{int(on)}+")
        if on:
            self._fade_to(zone, volume)
        self._settle(zone, "power", on)

    def set_source(self, zone: int, source: int) -> None:
        self._check_zone(zone)
        if source not in SOURCES:
            raise ValueError(f"source {source} is not 1-{SOURCES[-1]}")
        volume = self._volume(zone)
        self.command(f"!{zone}SS{source}+")
        self._fade_to(zone, volume)
        self._settle(zone, "source", source)

    def set_volume(self, zone: int, volume: int) -> None:
        self._check_zone(zone)
        if not 0 <= volume <= VOLUME_MAX:
            raise ValueError(f"volume {volume} is not 0-{VOLUME_MAX}")
        self.command(f"!{zone}VO{volume}+")
        with self._state:
            if zone in self._fades:
                self._fades[zone] = (volume, self._fades[zone][1])
        self.refresh(zone)

    def set_mute(self, zone: int, on: bool) -> None:
        self._check_zone(zone)
        volume = self._volume(zone)
        self.command(f"!{zone}MU{int(on)}+")
        if not on:
            self._fade_to(zone, volume)
        self.refresh(zone)

    def set_treble(self, zone: int, treble: int) -> None:
        self._set_level(zone, "TR", "treble", treble, TONE_MAX)

    def set_bass(self, zone: int, bass: int) -> None:
        self._set_level(zone, "BS", "bass", bass, TONE_MAX)

    def set_balance(self, zone: int, balance: int) -> None:
        self._set_level(zone, "BA", "balance", balance, BALANCE_MAX)

    def all_off(self) -> None:
        self.command("!AO+")
        self.refresh(*ZONES)

    # --- internals ----------------------------------------------------------------------

    def _set_level(self, zone: int, mnemonic: str, setting: str, value: int, top: int) -> None:
        self._check_zone(zone)
        if not 0 <= value <= top:
            raise ValueError(f"{setting} {value} is not 0-{top}")
        self.command(f"!{zone}{mnemonic}{value}+")
        self._settle(zone, setting, value)

    def _volume(self, zone: int) -> int | None:
        state = self.zones.get(zone)
        return None if state is None else state.volume

    def _fade_to(self, zone: int, volume: int | None) -> None:
        if volume is not None:
            with self._state:
                self._fades[zone] = (volume, time.monotonic() + FADE_SECONDS)

    def _faded_in(self, state: ZoneState) -> ZoneState:
        volume, until = self._fades.get(state.zone, (0, 0.0))
        if state.power and not state.mute and state.volume < volume and time.monotonic() < until:
            return replace(state, volume=volume)
        return state

    def _settle(self, zone: int, setting: str, value: bool | int) -> None:
        """Re-read one zone until it reports `value`. Reading all 8 takes a second on a real
        unit, so zones linked to this one are left to their activity reports (`!ZA1+`)."""
        deadline = time.monotonic() + SETTLE_TIMEOUT
        while True:
            self.refresh(zone)
            state = self.zones.get(zone)
            if state is None or getattr(state, setting) == value:
                return
            if time.monotonic() >= deadline:
                log.warning("Zone %d accepted %s=%s but still reports %s", zone, setting, value,
                            getattr(state, setting))
                return
            time.sleep(SETTLE_POLL)

    @staticmethod
    def _check_zone(zone: int) -> None:
        if zone not in ZONES:
            raise ValueError(f"zone {zone} is not 1-{ZONES[-1]}")

    def _check_line(self) -> None:
        if self.failure is not None:
            raise ControlError(f"the serial line is down: {self.failure}")

    def _write(self, message: str) -> None:
        wire.debug("TX    %s", message)
        self.port.write(message.encode("ascii"))

    def _discard_replies(self) -> None:
        while True:
            try:
                self._replies.get_nowait()
            except queue.Empty:
                return

    def _read_loop(self) -> None:
        pending = bytearray()
        try:
            while not self._stop.is_set():
                pending += self.port.read_some(READ_POLL)
                while (end := pending.find(b"\r")) >= 0:
                    line = pending[:end].decode("ascii", "replace").lstrip("\n")
                    del pending[: end + 1]
                    self._dispatch(line)
        except (ProtocolError, OSError) as exc:
            log.error("Lost the serial line: %s", exc)
            with self._state:
                self.failure = exc
                self._state.notify_all()
            if self.on_failure is not None:
                self.on_failure(exc)

    def _dispatch(self, line: str) -> None:
        wire.debug("RX    %s", line)
        if not line:
            return
        if not line.startswith("#"):
            self._replies.put(line)
            return
        try:
            status = parse_status(line)
        except ControlError as exc:
            log.warning("Ignoring %s", exc)  # one garbled line shouldn't take the remote down
            return
        if status is None:
            return  # a zone's source text (#zZM), not its state
        zone, state = status
        with self._state:
            if state is None:
                self._zones.pop(zone, None)
            else:
                self._zones[zone] = state
            self._reports[zone] = self._reports.get(zone, 0) + 1
            self._version += 1
            self._state.notify_all()
