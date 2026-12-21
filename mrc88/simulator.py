"""A simulated MRC88 for dry runs and tests: the device side as the firmware implements it."""
from __future__ import annotations

import re
import struct
import threading
from collections.abc import Generator
from pathlib import Path
from typing import ClassVar

from .checksum import MACRO_TABLE_IDS, expected_checksums
from .crc import xantech_crc16
from .errors import ProtocolError, SimulationError
from .fdl import BANK_SIZE, BANK_WINDOW, EXTERNAL_RAM, HC11_VECTOR_TABLE, INTERNAL_RAM, FdlFile, Segment
from .flashreader import PROGRAM, READ_COMMAND
from .host import (
    ACK, BACKUP_MARKERS, CHUNK_ATTEMPTS, CHUNK_FIRST, CHUNK_NEXT, CHUNK_RETRY, CHUNK_SIZE,
    CONTROL_MESSAGE, CONTROL_REPLY, HS_ACK, HS_PING, NAK, RECOVERY_BLOCK_REQUESTS, RECOVERY_SIZES,
    REPLY_CHECKSUMS, REPLY_WHOAMI, SEQ_BACKUP, SEQ_CHECKSUMS, SEQ_CONTROL, SEQ_FLASH, SEQ_ICONS,
    SEQ_MACRO_TABLES, SEQ_OPTIONS, SEQ_RAM_UPDATER, SEQ_RECOVERY, SEQ_WHOAMI, SYNC,
)
from .ports import BOOTSTRAP_BAUD, PROTOCOL_BAUD
from .recovery import RECOVERY_BLOCK_SIZE, pack_recovery

DeviceProgram = Generator[None, int, None]

PROJECT_SEQUENCES = (SEQ_BACKUP, SEQ_MACRO_TABLES, SEQ_OPTIONS, SEQ_ICONS)
CONTROL_MESSAGE_IN = re.compile(rb"[!?][^!?+]*\+")  # what the COM PORT frames (7:$A940)
CONTROL_READ_WAIT = 0.02
CONTROL_BUFFER = 256  # $69F2 holds at least the longest reply; its size isn't traced

SAMPLE_PROJECT = b"""<?xml version="1.0"?>
<DragonDropIR Version="4" DragonVersion="2.3.36.0"><Project Type="9">
<Library>
<GTLView><Item ID="30" Key="13" Name="Power"><GTL><Item><Macro>
<Command Type="6" Name="Pwr On" Brand="Xantech" Component="MRC88" AmpCmd="0">
<RoutingInfo Type="3" RS232SystemPort="0" EventInputMapping="0"><OutputList><Output Value="1"/>
</OutputList></RoutingInfo><Parameter>1</Parameter></Command>
</Macro></Item></GTL></Item></GTLView>
<PageContext><Item ID="2" Key="2" Name="Main" IncludeUniversal="1"><GTLView RefID="30"/></Item>
</PageContext>
</Library>
<Zone Key="1" Name="Kitchen"><Keypad Address="3" Backlight="0" GroupCode="25">
<UniversalPage><PageContext RefID="2"/></UniversalPage></Keypad><RC68List/></Zone>
</Project></DragonDropIR>
"""

# Zipped once: the archive records the time, so units made seconds apart would differ.
SAMPLE_BACKUP = pack_recovery("Simulated.ddp", SAMPLE_PROJECT)


class ControlParser:
    """The control-protocol parser (page 7 $AD55) for the zone settings it can query, with the
    ranges and reply formats in docs/mrc88-control-protocol.md. Replies end in CR."""

    ZONES = 8
    RANGES: ClassVar[dict[str, tuple[int, int]]] = {
        "PR": (0, 1), "SS": (1, 8), "VO": (0, 38), "MU": (0, 1), "TR": (0, 14), "BS": (0, 14), "BA": (0, 63),
    }
    STEPS: ClassVar[dict[str, tuple[str, int]]] = {
        "VI": ("VO", 1), "VD": ("VO", -1), "TI": ("TR", 1), "TD": ("TR", -1),
        "BI": ("BS", 1), "BD": ("BS", -1), "BR": ("BA", 1), "BL": ("BA", -1),
    }
    TOGGLES: ClassVar[dict[str, str]] = {"PT": "PR", "MT": "MU"}
    # No zone. The other system mnemonics of $AF2B aren't modelled.
    SYSTEM: ClassVar[dict[str, tuple[int, int] | None]] = {"AO": None, "ZA": (0, 1), "ZP": (0, 60)}
    # Reset values (page 5 $A90A).
    DEFAULTS: ClassVar[dict[str, int]] = {"PR": 0, "SS": 1, "VO": 0, "MU": 0, "TR": 7, "BS": 7, "BA": 32}
    SYNTAX = re.compile(rb"([!?])(\d*)([A-Za-z][A-Za-z0-9])(\d*)\+")

    def __init__(self) -> None:
        self.zones = {z: dict(self.DEFAULTS) for z in range(1, self.ZONES + 1)}
        self.system = {"ZA": 0, "ZP": 0}

    def handle(self, message: bytes) -> bytes:
        match = self.SYNTAX.fullmatch(message)
        if not match:
            return b"ERROR\r"
        kind, zone_text, mnemonic, arg_text = match.groups()
        name = mnemonic.decode().upper()
        query = kind == b"?"
        arg = int(arg_text) & 0xFF if arg_text else None  # the argument is kept as a byte ($AE59)
        if name in self.SYSTEM:
            return self._system(name, query, arg) if not zone_text else b"ERROR\r"
        zone = self.zones.get(int(zone_text)) if zone_text else None
        if zone is None:
            return b"ERROR\r"
        if query:
            if name in ("ZS", "ZD"):
                return self.status_line(int(zone_text))
            if name not in self.RANGES:
                return b"ERROR\r"
            return f"?{int(zone_text)}{name}{zone[name]}+\r".encode()
        if name in self.RANGES and arg is not None:
            low, high = self.RANGES[name]
            if not low <= arg <= high:
                return b"ERROR\r"
            zone[name] = arg
        elif name in self.STEPS and arg is None:
            target, step = self.STEPS[name]
            low, high = self.RANGES[target]
            zone[target] = min(high, max(low, zone[target] + step))
        elif name in self.TOGGLES and arg is None:
            zone[self.TOGGLES[name]] ^= 1
        else:
            return b"ERROR\r"
        return b"OK\r"

    def status_line(self, zone: int) -> bytes:
        """The `#zZS …+` line for a zone (7:$BE5F)."""
        fields = " ".join(f"{k}{v}" for k, v in self.zones[zone].items())
        return f"#{zone}ZS {fields} LS0 PS0+\r".encode()

    def _system(self, name: str, query: bool, arg: int | None) -> bytes:
        limits = self.SYSTEM[name]
        if query:
            return f"?{name}{self.system[name]}+\r".encode() if limits else b"ERROR\r"
        if limits is None:
            for zone in self.zones.values():
                zone["PR"] = 0
            return b"OK\r"
        if arg is None or not limits[0] <= arg <= limits[1]:
            return b"ERROR\r"
        self.system[name] = arg
        return b"OK\r"


class SimulatedControlPort:
    """The rear COM PORT of a unit whose project turns the control protocol on: messages in,
    replies out, and with `!ZA1+` a status line for each zone a message or `press` changed. The
    real unit sends those 0.5-1.05 s later; this one sends them at once."""

    def __init__(self, parser: ControlParser | None = None) -> None:
        self.parser = parser or ControlParser()
        self._received = bytearray()
        self._out = bytearray()
        self._ready = threading.Condition()

    def open(self, baud: int) -> None:
        if baud != PROTOCOL_BAUD:
            raise SimulationError(f"opened at {baud} baud; the COM PORT talks at {PROTOCOL_BAUD}")

    def close(self) -> None:
        pass

    def write(self, data: bytes) -> None:
        with self._ready:
            self._received += data
            while (match := CONTROL_MESSAGE_IN.search(self._received)) is not None:
                message = bytes(match.group())
                del self._received[: match.end()]
                before = self._snapshot()
                self._out += self.parser.handle(message)
                self._report(before)
            start = re.search(rb"[!?]", self._received)  # bytes before a message are skipped (7:$A940)
            del self._received[: start.start() if start else len(self._received)]
            self._ready.notify_all()

    def read_some(self, timeout: float) -> bytes:
        with self._ready:
            # Short waits, so a client's reader thread notices it should stop without delay.
            self._ready.wait_for(lambda: self._out, min(timeout, CONTROL_READ_WAIT))
            data = bytes(self._out)
            self._out.clear()
            return data

    def press(self, zone: int, **settings: int) -> None:
        """Change a zone as a keypad would, e.g. press(2, VO=12)."""
        with self._ready:
            before = self._snapshot()
            self.parser.zones[zone].update(settings)
            self._report(before)
            self._ready.notify_all()

    def _snapshot(self) -> dict[int, dict[str, int]]:
        return {zone: dict(state) for zone, state in self.parser.zones.items()}

    def _report(self, before: dict[int, dict[str, int]]) -> None:
        if not self.parser.system["ZA"]:
            return
        for zone, state in self.parser.zones.items():
            if state != before[zone]:
                self._out += self.parser.status_line(zone)


def sample_who_am_i(unit_type: int = 0x0060) -> bytes:
    """104 bytes like the reply from $6674: an MRC88 (0x0060), firmware 2.27, one keypad."""
    data = bytearray(0x68)
    data[0:4] = unit_type.to_bytes(2, "big") + bytes([27, 2])
    data[6:8] = bytes([25, 2])  # zone 1 keypad 1: v2.25
    data[70] = 0x12
    return bytes(data)


def _filler(page: int, size: int) -> bytes:
    """Bytes that differ by page and offset, so a swapped or shifted chunk shows up."""
    return bytes((page * 31 + i * 7 + i // 256) & 0xFF for i in range(size))


def _synthetic_image(role: str, *segments: Segment) -> FdlFile:
    return FdlFile(Path(f"synthetic-{role}"), segments)


def synthetic_images() -> dict[str, FdlFile]:
    """Stand-ins for Xantech's files, laid out like them but holding filler: enough for a dry
    run, and refused on a real port. Page and segment order follow mrc88_v227.fdl."""
    pages = [
        segment
        for page in (3, 2, 1, 0, 7, 6, 5, 4)
        for segment in (
            Segment(page, BANK_WINDOW, _filler(page, 1000)),
            Segment(page, HC11_VECTOR_TABLE, _filler(page, 42)),
        )
    ]
    return {
        "firmware": _synthetic_image("firmware", *pages),
        "updater": _synthetic_image("updater", Segment(3, EXTERNAL_RAM, _filler(8, 3967))),
        "booter": _synthetic_image("booter", Segment(3, INTERNAL_RAM, _filler(9, 302))),
        "loader": _synthetic_image("loader", Segment(3, EXTERNAL_RAM, _filler(10, 3960))),
    }


class SimulatedMrc88:
    """Modes follow the real unit: rom (bootstrap ROM) -> bootloader -> loader, and
    firmware -> updater, or -> reader if our flash reader was loaded. A flash or a finished
    read returns the unit to firmware mode on the next close.
    """

    def __init__(
        self,
        mode: str = "firmware",
        nak_transmissions: set[int] | None = None,
        backup: bytes | None = None,
        end_session_on_sync: bool = False,
        unit_type: int = 0x0060,
    ) -> None:
        self.mode = mode
        self.out = bytearray()
        self.internal_ram = bytearray()
        self.external_ram = bytearray()
        self.flashed: tuple[Segment, ...] = ()
        self.updater_loaded = False
        self.program_flash = [bytearray(b"\xff" * BANK_SIZE) for _ in range(8)]
        self.nak_transmissions = set(nak_transmissions or ())
        self.backup = SAMPLE_BACKUP if backup is None else backup
        self.who_am_i = sample_who_am_i(unit_type)
        self.tables: dict[str, bytes] = {}  # by wire id, as last received
        self.control = ControlParser()
        self.control_buffer = bytearray(CONTROL_BUFFER)  # $69F2: messages in, replies out
        # The real dispatcher ($E952) ends the session on 0xFF; the host code in this
        # package sends a spare 0xFF after some sequences, so tests keep the session open.
        self.end_session_on_sync = end_session_on_sync
        self.received: list[tuple[int, int, bytes]] = []  # (sequence, table id, data)
        self._transmissions = 0
        self._program: DeviceProgram | None = None

    def open(self, baud: int) -> None:
        expected = BOOTSTRAP_BAUD if self.mode == "rom" else PROTOCOL_BAUD
        if baud != expected:
            raise SimulationError(f"opened at {baud} baud; {self.mode} mode talks at {expected}")
        self.out.clear()
        programs = {"rom": self._rom, "bootloader": self._bootloader}
        self._program = programs.get(self.mode, self._session)()
        next(self._program)

    def close(self) -> None:
        if self._program is None:
            return
        self._program = None
        if self.mode == "rom" and self.internal_ram:
            self.mode = "bootloader"
        elif self.mode == "bootloader" and self.external_ram:
            self.mode = "loader"
        elif self.mode == "firmware" and self.updater_loaded:
            self.mode = "reader" if bytes(self.external_ram) == PROGRAM else "updater"
        elif self.mode == "reader" or (self.mode in ("updater", "loader") and self.flashed):
            self.mode = "firmware"
            self.updater_loaded = False

    def load_program_flash(self, segments: tuple[Segment, ...]) -> None:
        for segment in segments:
            start = segment.address - BANK_WINDOW
            self.program_flash[segment.page][start : start + len(segment.data)] = segment.data

    @property
    def checksums(self) -> bytes:
        """The '+' reply for what the unit holds now (see checksum.py)."""
        macro = {k: v for k, v in self.tables.items() if k in MACRO_TABLE_IDS}
        return expected_checksums(macro, self.backup)

    @property
    def active(self) -> bool:
        return self._program is not None

    def feed(self, data: bytes) -> None:
        for byte in data:
            if self._program is None:
                raise SimulationError("host wrote to a closed port or an ended session")
            try:
                self._program.send(byte)
            except StopIteration:
                if not self.end_session_on_sync:
                    raise SimulationError(f"device stopped listening in {self.mode} mode") from None
                self._program = None

    # --- byte-level helpers ---------------------------------------------------------------

    def _echo(self) -> Generator[None, int, int]:
        byte = yield
        self.out.append(byte)
        return byte

    def _echo_u16(self) -> Generator[None, int, int]:
        hi = yield from self._echo()
        lo = yield from self._echo()
        return hi << 8 | lo

    def _send_verify(self, value: int) -> Generator[None, int, None]:
        """Device-initiated byte that the host must echo (firmware $9F2D then $9F67)."""
        self.out.append(value)
        echo = yield
        if echo != value:
            raise SimulationError(f"host echoed {echo:#04x} for {value:#04x}")

    def _ignore(self) -> DeviceProgram:
        while True:
            yield

    # --- programs -------------------------------------------------------------------------

    def _rom(self) -> DeviceProgram:
        if (yield) != SYNC:
            raise SimulationError("bootstrap ROM expects 0xFF first")
        while True:
            self.internal_ram.append((yield from self._echo()))

    def _bootloader(self) -> DeviceProgram:
        if (yield from self._echo()) != SYNC:
            raise SimulationError("boot loader expects 0xFF first")
        while True:
            self.external_ram.append((yield from self._echo()))

    def _session(self) -> DeviceProgram:
        # Loader/updater code at $786C: send 0xFF until echoed, then 'Z', expect 0xA5.
        self.out.append(SYNC)
        while True:
            reply = yield
            if reply == HS_ACK:
                break
            if reply != SYNC:
                raise SimulationError(f"unexpected {reply:#04x} during the handshake")
            self.out.append(HS_PING)  # answer every 0xFF: the host may have read stale ones
        self.out.append(HS_ACK)
        if self.mode == "reader":
            yield from self._flash_reader()
        firmware = self.mode == "firmware"
        while True:
            command = yield from self._echo()
            if command == SYNC:
                if self.end_session_on_sync:
                    return
                continue
            if command == SEQ_RAM_UPDATER and firmware:
                segments = yield from self._receive_firmware()
                self.external_ram = bytearray(b"".join(s.data for s in segments))
                self.updater_loaded = True
            elif command == SEQ_FLASH and self.mode in ("updater", "loader"):
                self.flashed = yield from self._receive_firmware()
            elif command == SEQ_WHOAMI and firmware:
                yield from self._send_table(REPLY_WHOAMI, self.who_am_i)
                yield from self._send_verify(SYNC)
            elif command == SEQ_CHECKSUMS and firmware:
                yield from self._send_table(REPLY_CHECKSUMS, self.checksums)
                yield from self._send_verify(SYNC)
            elif command == SEQ_RECOVERY and firmware:
                yield from self._recovery()
            elif command == SEQ_CONTROL and firmware:
                yield from self._control()
            elif command in PROJECT_SEQUENCES and firmware:
                yield from self._receive_tables(command)
            else:
                raise SimulationError(f"unexpected command {command:#04x} in {self.mode} mode")

    def _flash_reader(self) -> DeviceProgram:
        """tools/hc11/flash_reader.s: READ_COMMAND, bank, address, length, then that much flash."""
        while (command := (yield)) != SYNC:
            if command != READ_COMMAND:
                continue
            self.out.append(command)
            page = (yield from self._echo()) & 7
            start = (yield from self._echo_u16()) & (BANK_SIZE - 1)
            length = yield from self._echo_u16()
            self.out += self.program_flash[page][start : start + length]
        self.out.append(SYNC)
        yield from self._ignore()  # restarting

    def _recovery(self) -> DeviceProgram:
        """Firmware page 2 $F6A3: sub-commands until 0xFF; each is echoed first."""
        blocks = [self.backup[:RECOVERY_BLOCK_SIZE], self.backup[RECOVERY_BLOCK_SIZE:]]
        replies = {
            RECOVERY_SIZES[0]: (RECOVERY_SIZES[1], struct.pack("<HH", *map(len, blocks))),
            **{req: (reply, blocks[i]) for i, (req, reply) in enumerate(RECOVERY_BLOCK_REQUESTS[2])},
        }
        while True:
            request = yield from self._echo()
            if request == SYNC:
                return
            if request not in replies:
                raise SimulationError(f"unexpected '%' request {request:#04x}")
            yield from self._send_table(*replies[request])

    def _control(self) -> DeviceProgram:
        """',' (page 2 $F4FB, then $F57F): echo bytes until a bare 0xFF, taking a 0xE1 packet
        into $69F2; run it, send 0xFF, then the 0xE2 reply and a 0xFF the host doesn't echo."""
        message = None
        while True:
            kind = yield
            if kind == SYNC:
                break
            self.out.append(kind)
            if kind == CONTROL_MESSAGE:
                message = yield from self._receive_data()
        buffer = self.control_buffer
        if message is not None:
            buffer[: len(message)] = message
            reply = self.control.handle(message)
            buffer[: len(reply)] = reply
        self.out.append(SYNC)
        yield from self._send_table(CONTROL_REPLY, bytes(buffer[: buffer.index(0)]))
        self.out.append(SYNC)

    def _receive_tables(self, command: int) -> DeviceProgram:
        """'&' (backup), '"' (macro tables), ')' (options) and '!' (icons): table id, then
        data, until 0xFF. '&' also has two id-only steps, 0x83 and 0x84."""
        blocks: list[bytes] = []
        if command == SEQ_MACRO_TABLES:  # the '"' handler ($ECA3) replaces the whole set
            self.tables = {k: v for k, v in self.tables.items() if k not in MACRO_TABLE_IDS}
        while True:
            table_id = yield from self._echo()
            if table_id == SYNC:
                break
            if command == SEQ_BACKUP and table_id in BACKUP_MARKERS:
                continue
            data = yield from self._receive_data()
            self.received.append((command, table_id, data))
            if command == SEQ_BACKUP:
                blocks.append(data)
            else:
                self.tables[chr(table_id)] = data
        if command == SEQ_BACKUP:
            self.backup = b"".join(blocks)

    def _receive_firmware(self) -> Generator[None, int, tuple[Segment, ...]]:
        count = yield from self._echo()
        segments = []
        for expected_index in range(1, count + 1):
            page = yield from self._echo()
            address = yield from self._echo_u16()
            length = yield from self._echo_u16()
            if (yield from self._echo()) != expected_index:
                raise SimulationError(f"segment index out of order (expected {expected_index})")
            data = yield from self._receive_data()
            if len(data) != length:
                raise SimulationError(f"segment {expected_index}: header {length}, got {len(data)}")
            segments.append(Segment(page, address, data))
        return tuple(segments)

    def _receive_data(self) -> Generator[None, int, bytes]:
        buf = bytearray()
        first = True
        while True:
            kind = yield from self._echo()
            if kind == SYNC:
                return bytes(buf)
            if kind not in (CHUNK_RETRY, CHUNK_FIRST if first else CHUNK_NEXT):
                raise SimulationError(f"unexpected chunk type {kind:#04x}")
            size = yield from self._echo()
            chunk = bytearray()
            for _ in range(size):
                chunk.append((yield))
            crc = (yield) << 8
            crc |= yield
            self._transmissions += 1
            if self._transmissions in self.nak_transmissions or crc != xantech_crc16(chunk):
                self.out.append(NAK)
                continue
            buf += chunk
            self.out.append(ACK)
            first = False

    def _send_table(self, reply: int, data: bytes) -> DeviceProgram:
        """Firmware trampoline $FBD1: reply id, then chunks the host must ACK, then 0xFF.
        Transmissions listed in nak_transmissions go out with a corrupted CRC."""
        yield from self._send_verify(reply)
        kind = CHUNK_FIRST
        for offset in range(0, len(data), CHUNK_SIZE):
            chunk = data[offset : offset + CHUNK_SIZE]
            for attempt in range(CHUNK_ATTEMPTS):
                yield from self._send_verify(kind if attempt == 0 else CHUNK_RETRY)
                yield from self._send_verify(len(chunk))
                self._transmissions += 1
                crc = xantech_crc16(chunk)
                if self._transmissions in self.nak_transmissions:
                    crc ^= 0xFFFF
                self.out += chunk + crc.to_bytes(2, "big")
                status = yield
                if status == ACK:
                    break
                if status != NAK:
                    raise SimulationError(f"chunk status {status:#04x} is neither ACK nor NAK")
            else:
                yield from self._ignore()  # the unit gives up; the host must time out
            kind = CHUNK_NEXT
        yield from self._send_verify(SYNC)


class SimulatedPort:
    def __init__(self, device: SimulatedMrc88) -> None:
        self.device = device

    def open(self, baud: int) -> None:
        self.device.open(baud)

    def close(self) -> None:
        self.device.close()

    def write(self, data: bytes) -> None:
        self.device.feed(data)

    def read(self, n: int, timeout: float) -> bytes:
        out = self.device.out
        if len(out) < n:
            raise ProtocolError(f"timed out (simulated) waiting for {n} byte(s); got {out.hex(' ')}")
        data = bytes(out[:n])
        del out[:n]
        return data

    def drain(self) -> None:
        pass

    def set_dtr(self, on: bool) -> None:
        pass

    def set_rts(self, on: bool) -> None:
        pass

    def sleep(self, seconds: float) -> None:
        pass
