"""Source icons as the keypad LCD shows them (CDEPrjTableIconSetMrc88::CRecord).

An icon set holds 8 icons of 31 x 9 pixels. BuildTopData packs rows 0-7 of each column into
one byte (bit = row), BuildBottomData row 8 into bit 0 of another; each half is 256 bytes with
CalculateIconDataCrc's CRC-16 of the first 0xFE bytes stored little-endian at 0xFE.
GetPixelColor lights a pixel when its red, green and blue are all 0; alpha is not looked at.
"""
from __future__ import annotations

import struct
import zlib

from .crc import xantech_crc16

ICON_WIDTH = 31  # CDETxnManagerMrc::GetSourceIconWidth, as the sample icons are
ICON_HEIGHT = 9
ICONS_PER_SET = 8  # CDEPrjTableIconSetMrc88::CRecord reserves 8 icons
HALF_BYTES = 0x100
CRC_OFFSET = 0xFE

LIT, UNLIT = "#", "."  # an icon's pixels as the web pages get them: one string per row

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_CHANNELS = {2: 3, 6: 4}  # colour type -> bytes per pixel (8-bit RGB, RGBA)


class IconError(Exception):
    """An icon image this port cannot read the way Dragon does."""


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def png_pixels(data: bytes) -> list[list[tuple[int, int, int]]]:
    """Rows of (r, g, b) from an 8-bit RGB or RGBA, non-interlaced PNG (zlib only)."""
    if not data.startswith(PNG_SIGNATURE):
        raise IconError("icon image is not a PNG")
    header, compressed, pos = None, bytearray(), len(PNG_SIGNATURE)
    while pos + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[pos : pos + 8])
        body = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if kind == b"IHDR":
            header = struct.unpack(">IIBBBBB", body)
        elif kind == b"IDAT":
            compressed += body
        elif kind == b"IEND":
            break
    if header is None:
        raise IconError("PNG has no IHDR")
    width, height, depth, colour, _, _, interlace = header
    if depth != 8 or colour not in PNG_CHANNELS or interlace:
        raise IconError(f"PNG depth {depth}, colour type {colour}, interlace {interlace} not supported")
    bpp = PNG_CHANNELS[colour]
    stride = width * bpp
    try:
        raw = zlib.decompress(bytes(compressed))
    except zlib.error as exc:
        raise IconError(f"PNG data does not decompress: {exc}") from exc
    if len(raw) != height * (stride + 1):
        raise IconError("PNG data is the wrong size for its header")
    rows: list[list[tuple[int, int, int]]] = []
    previous = bytearray(stride)
    for y in range(height):
        start = y * (stride + 1)
        kind, line = raw[start], bytearray(raw[start + 1 : start + 1 + stride])
        for x in range(stride):
            left = line[x - bpp] if x >= bpp else 0
            up_left = previous[x - bpp] if x >= bpp else 0
            predictor = {
                0: 0, 1: left, 2: previous[x], 3: (left + previous[x]) // 2,
                4: _paeth(left, previous[x], up_left),
            }.get(kind)
            if predictor is None:
                raise IconError(f"PNG filter type {kind}")
            line[x] = (line[x] + predictor) & 0xFF
        rows.append([(line[x], line[x + 1], line[x + 2]) for x in range(0, stride, bpp)])
        previous = line
    return rows


def lit_pixels(data: bytes) -> list[list[bool]]:
    """Rows of lit pixels, as GetPixelColor decides: red, green and blue all 0."""
    return [[pixel == (0, 0, 0) for pixel in row] for row in png_pixels(data)]


def pixel_rows(image: bytes) -> list[str] | None:
    """An icon's pixels for a web page, or None when it is not a readable 31 x 9 icon."""
    try:
        rows = lit_pixels(image)
    except IconError:
        return None
    if len(rows) != ICON_HEIGHT or any(len(row) != ICON_WIDTH for row in rows):
        return None
    return ["".join(LIT if on else UNLIT for on in row) for row in rows]


def icon_png(lit: list[list[bool]]) -> bytes:
    """An 8-bit RGB PNG of `lit` rows: black where lit, white elsewhere, as `png_pixels` reads."""
    if not lit or any(len(row) != len(lit[0]) for row in lit):
        raise IconError("icon rows must all be the same length")

    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I4s", len(body), kind) + body + struct.pack(">I", zlib.crc32(kind + body))

    header = struct.pack(">IIBBBBB", len(lit[0]), len(lit), 8, 2, 0, 0, 0)  # 8-bit RGB, no interlace
    raw = b"".join(b"\x00" + b"".join(b"\x00\x00\x00" if on else b"\xff\xff\xff" for on in row) for row in lit)
    return PNG_SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def icon_set_data(images: list[bytes]) -> tuple[bytes, bytes]:
    """BuildTopData and BuildBottomData for one icon set."""
    if len(images) != ICONS_PER_SET:
        raise IconError(f"icon set of {len(images)} icons; only full sets of {ICONS_PER_SET} are confirmed")
    top, bottom = bytearray(HALF_BYTES), bytearray(HALF_BYTES)
    for slot, image in enumerate(images):
        rows = png_pixels(image)
        if len(rows) != ICON_HEIGHT or any(len(row) != ICON_WIDTH for row in rows):
            size = f"{len(rows[0]) if rows else 0} x {len(rows)}"
            raise IconError(f"icon is {size}; expected {ICON_WIDTH} x {ICON_HEIGHT}")
        for x in range(ICON_WIDTH):
            lit = [row[x] == (0, 0, 0) for row in rows]
            top[slot * ICON_WIDTH + x] = sum(1 << y for y in range(8) if lit[y])
            bottom[slot * ICON_WIDTH + x] = int(lit[8])
    for half in (top, bottom):
        half[CRC_OFFSET : CRC_OFFSET + 2] = xantech_crc16(bytes(half[:CRC_OFFSET])).to_bytes(2, "little")
    return bytes(top), bytes(bottom)
