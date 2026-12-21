"""Host side of the Dragon serial protocol: firmware upgrades, project upload, queries.

References: docs/mrc88-firmware-protocol.md, docs/mrc88-project-transfer.md.
"""
from __future__ import annotations

import contextlib
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass

from .crc import xantech_crc16
from .errors import ProtocolError, UnitTypeError
from .fdl import FdlFile, Segment
from .flashreader import FLASH_READER, READ_BLOCK, READ_COMMAND, READER_FIRMWARE
from .ports import BOOTSTRAP_BAUD, PROTOCOL_BAUD, Port
from .recovery import MAX_RECOVERY_BLOCKS, split_recovery

log = logging.getLogger("mrc88")

CHUNK_SIZE = 128
CHUNK_ATTEMPTS = 3
LOADER_ECHO_BLOCK = 10
ECHO_TIMEOUT = 5.0
# Dragon waits 10 s per chunk ACK when loading RAM and 90 s while flashing. A timeout
# mid-flash is the worst failure, so use the longer window everywhere.
CHUNK_STATUS_TIMEOUT = 90.0
# Dragon allows 60-90 s for the unit to start answering a query (it may be busy
# checksumming or reading flash first).
REPLY_TIMEOUT = 90.0
HANDSHAKE_MAX_BYTES = 10

SYNC = 0xFF
ACK, NAK = 0x06, 0x03
HS_PING, HS_ACK = 0x5A, 0xA5
CHUNK_FIRST, CHUNK_NEXT, CHUNK_RETRY = 0x11, 0x17, 0x14

SEQ_FLASH = ord("#")
SEQ_RAM_UPDATER = ord("*")
SEQ_WHOAMI = ord("(")
SEQ_RECOVERY = ord("%")
SEQ_CHECKSUMS = ord("+")
REPLY_WHOAMI = 0xA1
REPLY_CHECKSUMS = 0xD1

# Control-protocol messages over the programming session (docs/mrc88-control-protocol.md):
# ',' (firmware page 2 $F4FB) takes a 0xE1 packet, runs it through the COM PORT's parser
# (page 7 $AC90) and replies in a 0xE2 packet ($F57F). Dragon never sends ','.
SEQ_CONTROL = ord(",")
CONTROL_MESSAGE, CONTROL_REPLY = 0xE1, 0xE2
CONTROL_MAX = 100  # the COM PORT's receive buffer (page 6 $B43D); the ',' buffer's size isn't traced
CONTROL_SYNTAX = re.compile(rb"[!?][0-9A-Za-z]*\+")  # $AD55; the parser also checks the fields

# Project transfer (CDEXferMRC44::TransferProjectInternal, CDEXferMRC88 constructor).
SEQ_BACKUP = ord("&")
SEQ_MACRO_TABLES = ord('"')
SEQ_OPTIONS = ord(")")
SEQ_ICONS = ord("!")
BACKUP_MARKERS = (0x83, 0x84)  # TransferProjectRecoveryData: sent before the blocks
BACKUP_BLOCK_IDS = (0x81, 0x82)  # SendPrjRecoveryBlock
MACRO_TABLE_ORDER = "MABCFGLJKDIHE"
OPTIONS_TABLE_ID = "\xb1"  # GetOptionsTableType: table 0x11 goes out under id 0xB1
ICON_TABLE_ORDER = ":;<="
PROJECT_TABLE_IDS = frozenset(MACRO_TABLE_ORDER + OPTIONS_TABLE_ID + ICON_TABLE_ORDER)
# Dragon allows the unit 90 s to echo '"' and ')' while it prepares its memory.
PREPARE_TIMEOUT = 90.0
# After an upload: up to 12 tries, each a 5 s handshake timeout then a 5 s pause (about 2 min).
APPLY_ATTEMPTS = 12
APPLY_RETRY_DELAY = 5.0

# Who-am-I bytes 0-1 are the HC11 word at $6674 (big-endian). v2.27 sets 0x0060 at reset and
# 0x0070 when the board probes as an MRAUDIO8X8 ($AD01); its banner ($B84C) prints "MRA88"
# for 0x0070 and "MRC88" otherwise. Anything else (an MRC88m, other firmware) is refused.
UNIT_MODELS = {0x0060: "MRC88", 0x0070: "MRAUDIO8X8"}

# Sub-commands of '%' (firmware page 2 $F6A3) and the id the unit replies with.
RECOVERY_SIZES = (ord("s"), ord("|"))
RECOVERY_BLOCK_REQUESTS = {
    1: ((0x71, 0x7A),),
    2: ((0x71, 0x7A), (0x72, 0x7B)),
    3: ((0x74, 0x7D),),  # Dragon supports it; v2.27 firmware does not answer it
}


@dataclass(frozen=True)
class RecoverySizes:
    first: int
    second: int
    third: int

    @classmethod
    def parse(cls, data: bytes) -> RecoverySizes:
        """CDEXferMRC88::GetProjectRecoveryBlockSize: little-endian u16, u16, u32."""
        first = int.from_bytes(data[0:2], "little") if len(data) >= 2 else 0
        second = int.from_bytes(data[2:4], "little") if len(data) >= 4 else 0
        third = int.from_bytes(data[4:8], "little") if len(data) >= 8 else 0
        return cls(first, second, third)

    @property
    def kind(self) -> int:
        """CDEXferMRC88::GetPrjRecoveryType: 0 means no backup is stored."""
        if self.third:
            return 3
        if self.second:
            return 2
        return 1 if self.first else 0


@dataclass(frozen=True)
class FlashDifference:
    """Bytes of one segment that the unit's flash holds differently from the image."""

    page: int
    address: int  # of the first one
    count: int
    expected: int
    found: int


@dataclass(frozen=True)
class WhoAmI:
    """Reply to '(' (CDEPrjWhoAmIMrc/Mrc88::ParseVersionInfo). Keypad versions are byte pairs,
    minor then major: the firmware converts the BCD version a keypad reports ($C498)."""

    raw: bytes
    unit_type: int
    firmware_major: int
    firmware_minor: int
    keypads: dict[tuple[int, int], tuple[int, int]]
    hc05_version: int | None  # raw byte: its encoding is not traced

    @classmethod
    def parse(cls, data: bytes) -> WhoAmI:
        if len(data) < 6:
            raise ProtocolError(f"who-am-I reply too short ({len(data)} bytes)")
        unit_type = int.from_bytes(data[0:2], "big")
        keypads: dict[tuple[int, int], tuple[int, int]] = {}
        hc05 = None
        if len(data) >= 0x47:
            for zone in range(8):
                for slot in range(4):
                    offset = 6 + 2 * (4 * zone + slot)
                    version = (data[offset], data[offset + 1])
                    if version != (0, 0):
                        keypads[(zone + 1, slot + 1)] = version
            hc05 = data[70]
        return cls(bytes(data), unit_type, data[3], data[2], keypads, hc05)

    @property
    def keypad_versions(self) -> dict[tuple[int, int], str]:
        """By (zone, keypad slot): "2.25" for the pair (25, 2)."""
        return {slot: f"{major}.{minor:02d}" for slot, (minor, major) in self.keypads.items()}

    @property
    def firmware_version(self) -> str:
        # Binary, not BCD: v2.27's who-am-I template (page 3, $B5AA) starts 00 60 1B 02, and a
        # real v2.27 unit reports 1B 02.
        return f"{self.firmware_major}.{self.firmware_minor:02d}"

    @property
    def model(self) -> str | None:
        return UNIT_MODELS.get(self.unit_type)


class Mrc88Host:
    def __init__(self, port: Port) -> None:
        self.port = port
        self.flash_started = False

    # --- primitives -----------------------------------------------------------------------

    def send_verify(self, *values: int, timeout: float = ECHO_TIMEOUT) -> None:
        for value in values:
            self.port.write(bytes([value]))
            echo = self.port.read(1, timeout)[0]
            if echo != value:
                raise ProtocolError(f"sent {value:#04x}, device echoed {echo:#04x}")

    def send_verify_u16(self, value: int) -> None:
        self.send_verify(value >> 8, value & 0xFF)

    def send_verify_blocks(self, data: bytes, block: int) -> None:
        for offset in range(0, len(data), block):
            part = data[offset : offset + block]
            self.port.write(part)
            echo = self.port.read(len(part), ECHO_TIMEOUT)
            if echo != part:
                raise ProtocolError(f"echo mismatch at offset {offset}: {echo.hex(' ')}")

    def receive_echo(self, timeout: float = ECHO_TIMEOUT) -> int:
        """COSComm::ReceiveAndSendBack: read one byte and send it straight back."""
        byte = self.port.read(1, timeout)
        self.port.write(byte)
        return byte[0]

    def receive_sequence(self, expected: int) -> None:
        byte = self.receive_echo(REPLY_TIMEOUT)
        if byte != expected:
            raise ProtocolError(f"expected {expected:#04x} from the unit, got {byte:#04x}")

    def handshake(self) -> None:
        """COSCommMrc::SyncWithDevice + the MRC88 override. The port must be open."""
        self.port.set_dtr(True)
        self.port.set_rts(False)
        for _ in range(HANDSHAKE_MAX_BYTES):
            byte = self.port.read(1, ECHO_TIMEOUT)[0]
            if byte == HS_ACK:
                self.port.set_rts(True)
                return
            if byte in (HS_PING, SYNC):
                self.port.write(bytes([HS_ACK if byte == HS_PING else SYNC]))
        raise ProtocolError(f"no handshake after {HANDSHAKE_MAX_BYTES} bytes")

    def open_session(self) -> None:
        self.port.open(PROTOCOL_BAUD)
        self.handshake()

    def end_sync(self) -> None:
        self.send_verify(SYNC)
        self.port.close()

    @contextlib.contextmanager
    def sequence(self, code: int, timeout: float = ECHO_TIMEOUT) -> Iterator[None]:
        self.send_verify(code, timeout=timeout)
        yield
        self.send_verify(SYNC)

    def send_data(self, data: bytes) -> None:
        kind = CHUNK_FIRST
        for offset in range(0, len(data), CHUNK_SIZE):
            chunk = data[offset : offset + CHUNK_SIZE]
            trailer = xantech_crc16(chunk).to_bytes(2, "big")
            for attempt in range(CHUNK_ATTEMPTS):
                self.send_verify(kind if attempt == 0 else CHUNK_RETRY, len(chunk))
                self.port.write(chunk + trailer)
                status = self.port.read(1, CHUNK_STATUS_TIMEOUT)[0]
                if status == ACK:
                    break
                log.warning("    chunk at +%d rejected (status %#04x), retrying", offset, status)
            else:
                raise ProtocolError(f"chunk at +{offset} rejected {CHUNK_ATTEMPTS} times")
            kind = CHUNK_NEXT
        self.send_verify(SYNC)

    def receive_data(self) -> bytes:
        """COSCommMrc::ReceiveData: the mirror image of send_data, host side ACKs."""
        buf = bytearray()
        while True:
            for _ in range(CHUNK_ATTEMPTS):
                kind = self.receive_echo(REPLY_TIMEOUT)
                if kind == SYNC:
                    return bytes(buf)
                size = self.receive_echo()
                chunk = self.port.read(size, ECHO_TIMEOUT)
                crc = int.from_bytes(self.port.read(2, ECHO_TIMEOUT), "big")
                if crc == xantech_crc16(chunk):
                    self.port.write(bytes([ACK]))
                    buf += chunk
                    break
                log.warning("    chunk at +%d failed its CRC, asking for it again", len(buf))
                self.port.write(bytes([NAK]))
            else:
                raise ProtocolError(f"chunk at +{len(buf)} failed its CRC {CHUNK_ATTEMPTS} times")

    # --- read-only queries ----------------------------------------------------------------

    def probe(self) -> None:
        self.open_session()
        self.end_sync()

    def _query(self, command: int, reply: int) -> bytes:
        """'(' and '+' (CDEXferMRC::GetVersionSequence, CDEXfer2MRC::GetTableCrcs)."""
        self.open_session()
        self.send_verify(command)
        self.receive_sequence(reply)
        data = self.receive_data()
        self.receive_sequence(SYNC)
        self.end_sync()
        return data

    def control(self, message: bytes) -> bytes:
        """Send one control-protocol message (e.g. b"!1PR1+") through ',' and return the
        unit's reply up to its CR: b"OK", b"ERROR", or a query's answer."""
        if len(message) > CONTROL_MAX or not CONTROL_SYNTAX.fullmatch(message):
            raise ValueError(f"{message!r} is not a control message: '!' or '?', letters and digits, then '+'")
        self.open_session()
        self.send_verify(SEQ_CONTROL)
        self.send_verify(CONTROL_MESSAGE)
        self.send_data(message)
        # $F534 leaves its packet loop on 0xFF without echoing it, runs the message, then
        # sends 0xFF ($F572): an echo that comes late.
        self.send_verify(SYNC, timeout=REPLY_TIMEOUT)
        self.receive_sequence(CONTROL_REPLY)
        reply = self.receive_data()
        # $F5BA sends 0xFF and, unlike the '+' reply ($F4DB), doesn't wait for an echo.
        end = self.port.read(1, ECHO_TIMEOUT)[0]
        if end != SYNC:
            raise ProtocolError(f"expected 0xff after the control reply, got {end:#04x}")
        self.end_sync()
        # The reply is written over the message in the same buffer and sent up to the first
        # NUL, so whatever is left of the message follows its CR.
        line, cr, _ = reply.partition(b"\r")
        if not cr:
            raise ProtocolError(f"control reply without a CR: {reply!r}")
        return line

    def who_am_i(self) -> WhoAmI:
        return WhoAmI.parse(self._query(SEQ_WHOAMI, REPLY_WHOAMI))

    def checksums(self) -> bytes:
        """Two 4-byte results: the project tables area, then the stored project backup."""
        return self._query(SEQ_CHECKSUMS, REPLY_CHECKSUMS)

    def checksums_after_upload(self) -> bytes:
        """checksums(), retried while the unit applies a new project: a real MRC88 did not
        answer the handshake right after an upload, and did 30 s later."""
        for attempt in range(1, APPLY_ATTEMPTS + 1):
            try:
                return self.checksums()
            except ProtocolError:
                self.port.close()
                if attempt == APPLY_ATTEMPTS:
                    raise
                log.info("The unit is still applying the project; retrying in %g s", APPLY_RETRY_DELAY)
                self.port.sleep(APPLY_RETRY_DELAY)
        raise AssertionError("unreachable")

    def _recovery_request(self, request: int, reply: int) -> bytes:
        """CDEXferMRC88::GetPrjRecoveryDataBlock / GetProjectRecoveryBlockSize."""
        self.open_session()
        with self.sequence(SEQ_RECOVERY):
            self.send_verify(request)
            self.receive_sequence(reply)
            data = self.receive_data()
        self.end_sync()
        return data

    def recovery_sizes(self) -> RecoverySizes:
        return RecoverySizes.parse(self._recovery_request(*RECOVERY_SIZES))

    def read_recovery(self, sizes: RecoverySizes) -> bytes:
        """The compressed project backup Dragon stored in the unit (RecoverProjectInternal)."""
        if sizes.kind == 0:
            raise ProtocolError("the unit holds no project backup")
        blocks = []
        for index, (request, reply) in enumerate(RECOVERY_BLOCK_REQUESTS[sizes.kind], start=1):
            log.info("  reading backup block %d", index)
            blocks.append(self._recovery_request(request, reply))
        return b"".join(blocks)

    # --- project upload -------------------------------------------------------------------

    def send_table(self, table_id: str, data: bytes) -> None:
        """CDEXferMRC::SendTable: the id, echoed, then the table as data."""
        self.send_verify(ord(table_id))
        self.send_data(data)

    def upload_project(self, backup: bytes, tables: dict[str, bytes]) -> None:
        """CDEXferMRC44::TransferProjectInternal: the backup copy in one session, then the
        macro tables, options and icons in a second. `tables` is keyed by wire id."""
        blocks = split_recovery(backup)
        if not 1 <= len(blocks) <= MAX_RECOVERY_BLOCKS:
            raise ValueError(
                f"the project backup is {len(backup)} bytes; the unit holds 1 to "
                f"{MAX_RECOVERY_BLOCKS} blocks of {len(blocks[0]) if blocks else 0xBE00:#x}"
            )
        if set(tables) != PROJECT_TABLE_IDS:
            missing = sorted(PROJECT_TABLE_IDS - set(tables))
            extra = sorted(set(tables) - PROJECT_TABLE_IDS)
            raise ValueError(f"project tables: missing {missing}, unexpected {extra}")
        self.check_unit_type()

        log.info("Stage 1/2: project backup (%d bytes, %d block(s))", len(backup), len(blocks))
        self.open_session()
        with self.sequence(SEQ_BACKUP):
            self.send_verify(*BACKUP_MARKERS)
            for block_id, block in zip(BACKUP_BLOCK_IDS, blocks, strict=False):
                self.send_verify(block_id)
                self.send_data(block)
        self.end_sync()

        log.info("Stage 2/2: project tables")
        self.open_session()
        with self.sequence(SEQ_MACRO_TABLES, PREPARE_TIMEOUT):
            for table_id in MACRO_TABLE_ORDER:
                log.info("  table %s: %5d bytes", table_id, len(tables[table_id]))
                self.send_table(table_id, tables[table_id])
        with self.sequence(SEQ_OPTIONS, PREPARE_TIMEOUT):
            self.send_table(OPTIONS_TABLE_ID, tables[OPTIONS_TABLE_ID])
        with self.sequence(SEQ_ICONS):
            for table_id in ICON_TABLE_ORDER:
                self.send_table(table_id, tables[table_id])
        self.end_sync()

    # --- reading the program flash --------------------------------------------------------

    def _read_flash(self, page: int, address: int, length: int) -> bytes:
        self.send_verify(READ_COMMAND, page)
        self.send_verify_u16(address)
        self.send_verify_u16(length)
        return self.port.read(length, length * 10 / PROTOCOL_BAUD + ECHO_TIMEOUT)

    def _read_flash_checked(self, page: int, address: int, expected: bytes) -> bytes:
        """Read until the data matches `expected` or two reads agree: the reader sends no CRC,
        so a single differing read could be line noise."""
        previous = None
        for _ in range(CHUNK_ATTEMPTS):
            data = self._read_flash(page, address, len(expected))
            if data in (expected, previous):
                return data
            log.warning("    page %d $%04X differs from the image, reading it again", page, address)
            previous = data
        raise ProtocolError(f"page {page} ${address:04X} read differently {CHUNK_ATTEMPTS} times: bad line?")

    def _compare_segment(self, segment: Segment) -> FlashDifference | None:
        found = b"".join(
            self._read_flash_checked(segment.page, segment.address + at, segment.data[at : at + READ_BLOCK])
            for at in range(0, len(segment.data), READ_BLOCK)
        )
        differing = [at for at, (want, got) in enumerate(zip(segment.data, found, strict=True)) if want != got]
        if not differing:
            return None
        first = differing[0]
        return FlashDifference(
            segment.page, segment.address + first, len(differing), segment.data[first], found[first]
        )

    def verify_firmware(self, firmware: FdlFile) -> list[FlashDifference]:
        """Compare the unit's program flash with an image, through our own RAM program
        (flashreader.py), which never writes flash. The '*' that loads it does: the firmware
        rewrites the first sector of project storage with its own contents to unlock and relock
        that chip (2:$BC87, 2:$BBB6). The unit restarts afterwards, as after an upgrade."""
        info = self.check_unit_type()
        if info.firmware_version != READER_FIRMWARE:
            raise UnitTypeError(
                f"the unit runs firmware {info.firmware_version}, but the flash reader was only tested with "
                f"{READER_FIRMWARE}. Refusing to load it; nothing was written."
            )
        log.info("Loading the flash reader into RAM (%d bytes)", FLASH_READER.size)
        self.open_session()
        with self.sequence(SEQ_RAM_UPDATER):
            self.send_firmware(FLASH_READER)
        self.end_sync()
        self.port.sleep(0.5)

        log.info("Reading %d bytes of flash, about %d min", firmware.size,
                 round(firmware.size * 10 / PROTOCOL_BAUD / 60))
        self.open_session()
        differences = []
        for index, segment in enumerate(firmware.segments, start=1):
            difference = self._compare_segment(segment)
            log.info("  segment %2d/%d  page %d  $%04X  %5d bytes  %s", index, len(firmware.segments),
                     segment.page, segment.address, len(segment.data), "DIFFERS" if difference else "ok")
            if difference:
                differences.append(difference)
        self.end_sync()
        return differences

    # --- firmware upgrades ----------------------------------------------------------------

    def send_firmware(self, fdl: FdlFile) -> None:
        self.send_verify(len(fdl.segments))
        for index, seg in enumerate(fdl.segments, start=1):
            log.info(
                "  segment %2d/%d  page %d  $%04X  %5d bytes",
                index, len(fdl.segments), seg.page, seg.address, len(seg.data),
            )
            self.send_verify(seg.page)
            self.send_verify_u16(seg.address)
            self.send_verify_u16(len(seg.data))
            self.send_verify(index)
            self.send_data(seg.data)

    def check_unit_type(self) -> WhoAmI:
        info = self.who_am_i()
        if info.model is None:
            raise UnitTypeError(
                f"the unit reports type {info.unit_type:#06x} (firmware {info.firmware_version}), "
                f"not a plain MRC88 or MRAUDIO8X8 ({', '.join(f'{t:#06x}' for t in UNIT_MODELS)}). "
                "Refusing to write to it; nothing was written."
            )
        log.info("Unit reports %s, firmware %s", info.model, info.firmware_version)
        return info

    def warm_upgrade(self, updater: FdlFile, firmware: FdlFile) -> None:
        self.check_unit_type()
        log.info("Stage 1/2: loading %s into RAM through the running firmware", updater.path.name)
        self.open_session()
        with self.sequence(SEQ_RAM_UPDATER):
            self.send_firmware(updater)
        self.end_sync()
        self.port.sleep(0.5)

        log.info("Stage 2/2: flashing %s (do not power off)", firmware.path.name)
        self.open_session()
        self.flash_started = True
        with self.sequence(SEQ_FLASH):
            self.send_firmware(firmware)
        self.end_sync()

    def cold_upgrade(self, booter: FdlFile, loader: FdlFile, firmware: FdlFile) -> None:
        port = self.port
        log.info("Stage 1/3: HC11 bootstrap ROM <- %s (1200 baud)", booter.path.name)
        port.open(BOOTSTRAP_BAUD)
        port.set_dtr(True)
        port.set_rts(True)
        port.write(bytes([SYNC]))
        port.sleep(0.01)
        payload = booter.segments[0].data
        port.write(payload)
        port.sleep(0.01)
        port.drain()
        echo = port.read(len(payload), len(payload) * 10 / BOOTSTRAP_BAUD + ECHO_TIMEOUT)
        if echo != payload:
            raise ProtocolError(
                "bootstrap ROM echo does not match the boot loader. Was LEVEL RESET held "
                "while powering on? (Nothing has been written to flash.)"
            )
        port.close()
        port.sleep(0.5)

        log.info("Stage 2/3: boot loader <- %s (9600 baud)", loader.path.name)
        port.open(PROTOCOL_BAUD)
        port.set_rts(False)
        port.set_dtr(True)
        port.set_rts(True)
        self.send_verify(SYNC)
        self.send_verify_blocks(loader.segments[0].data, LOADER_ECHO_BLOCK)
        port.close()
        port.sleep(0.5)

        log.info("Stage 3/3: flashing %s (do not power off)", firmware.path.name)
        port.open(PROTOCOL_BAUD)
        port.set_dtr(False)
        port.set_rts(False)
        port.drain()
        self.handshake()
        self.flash_started = True
        with self.sequence(SEQ_FLASH):
            self.send_firmware(firmware)
        self.end_sync()

