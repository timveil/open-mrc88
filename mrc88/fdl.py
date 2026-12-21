"""Xantech .fdl firmware files."""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

from .errors import FirmwareFileError

HC11_VECTOR_TABLE = 0xFFD6
BANK_WINDOW = 0x8000
BANK_SIZE = 0x8000
INTERNAL_RAM = 0x0000
EXTERNAL_RAM = 0x7000

# Where each image sits under the Firmware folder Universal Dragon 2.3.36 installs.
DRAGON_PATHS = {
    "firmware": Path("MRC88/mrc88_v227.fdl"),
    "updater": Path("MRC/Bootstrap/mrc88updater.bin"),
    "booter": Path("MRC/Bootstrap/mrc88bootload.bin"),
    "loader": Path("MRC/Bootstrap/mrc88loader.bin"),
}

# SHA-256 of Xantech's own files. All but v2.23 were checked against the 2.3.36 installer,
# which doesn't include that older image.
KNOWN_SHA256 = {
    "firmware": {
        "e5162a6c68acbe4717b7438eed66a6f6d8ddae683eba5310e5465d638faf3e9c": "v2.27",
        "c7ec427e36d8ba381c9aeb63551f09a2e185fc42099e4ddd6b8e5d2408573573": "v2.23",
    },
    "updater": {"1dc97ec4f6e38545aa15b8dbea6e94369c3797459f9bc6d18185e73f017aaa06": "MRC88 updater"},
    "booter": {"f6dddd8984eb25e5911bb857b44e3ad3d72a93fc9aaa1fa2e23d23a89c0d4061": "MRC88 boot loader"},
    "loader": {"ef4473e4bb2f3164ddaf7c6c1c83fbb3473315c102f061515db426940a10379e": "MRC88 loader"},
}


@dataclass(frozen=True)
class Segment:
    page: int
    address: int
    data: bytes


@dataclass(frozen=True)
class FdlFile:
    path: Path
    segments: tuple[Segment, ...]
    sha256: str | None = None  # of the file; None for an image that wasn't read from one

    @property
    def size(self) -> int:
        return sum(len(s.data) for s in self.segments)


def load_fdl(path: Path) -> FdlFile:
    raw = path.read_bytes()
    if len(raw) < 8:
        raise FirmwareFileError(f"{path}: too short to be an .fdl file")
    version, count, data_size = struct.unpack_from("<HHI", raw, 0)
    table_end = 8 + 16 * count
    if version != 1 or not 0 < count <= 0xFF or table_end + data_size != len(raw):
        raise FirmwareFileError(
            f"{path}: bad header (version={version}, segments={count}, "
            f"data={data_size}, file={len(raw)})"
        )
    segments = []
    for i in range(count):
        page, address, length, offset = struct.unpack_from("<IIII", raw, 8 + 16 * i)
        if offset + length > data_size:
            raise FirmwareFileError(f"{path}: segment {i} runs past the end of the file")
        start = table_end + offset
        segments.append(Segment(page, address, raw[start : start + length]))
    return FdlFile(path, tuple(segments), hashlib.sha256(raw).hexdigest())


def find_image(firmware_dir: Path, role: str) -> Path:
    """The role's file in a copy of Dragon's Firmware folder, or directly in firmware_dir."""
    relative = DRAGON_PATHS[role]
    for candidate in (firmware_dir / relative, firmware_dir / relative.name):
        if candidate.is_file():
            return candidate
    raise FirmwareFileError(f"{firmware_dir}: no {relative} or {relative.name} in it")


def check_known_image(role: str, fdl: FdlFile) -> None:
    """Refuse a file that isn't byte for byte one of Xantech's: the layout checks can't tell
    a damaged or modified image from a good one."""
    if fdl.sha256 not in KNOWN_SHA256[role]:
        raise FirmwareFileError(
            f"{fdl.path}: not a known MRC88 {role} file (SHA-256 {fdl.sha256}). "
            f"Known: {', '.join(KNOWN_SHA256[role].values())}. Refusing to flash it."
        )


def check_firmware_image(fdl: FdlFile) -> None:
    pages = {s.page for s in fdl.segments}
    code = {s.page for s in fdl.segments if s.address == BANK_WINDOW}
    vectors = {
        s.page for s in fdl.segments if s.address == HC11_VECTOR_TABLE and len(s.data) == 42
    }
    in_window = all(
        s.address >= BANK_WINDOW and s.address + len(s.data) <= 0x10000 for s in fdl.segments
    )
    if pages != set(range(8)) or code != pages or vectors != pages or not in_window:
        raise FirmwareFileError(
            f"{fdl.path}: not an MRC88 firmware image (expected 8 banked pages, each with "
            "code at $8000 and an HC11 vector table; MRC88m files use a different layout)"
        )


def check_ram_image(fdl: FdlFile, address: int, max_size: int) -> None:
    if len(fdl.segments) != 1:
        raise FirmwareFileError(f"{fdl.path}: expected 1 segment, found {len(fdl.segments)}")
    seg = fdl.segments[0]
    if seg.address != address or len(seg.data) > max_size:
        raise FirmwareFileError(
            f"{fdl.path}: expected <= {max_size} bytes at ${address:04X}, "
            f"found {len(seg.data)} bytes at ${seg.address:04X}"
        )
