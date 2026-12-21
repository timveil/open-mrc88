"""The CRC Xantech uses on serial data chunks."""
from __future__ import annotations


def _crc_table_entry(byte: int) -> int:
    crc, value = 0, byte << 8
    for _ in range(8):
        mixed = value ^ crc
        crc = (crc << 1) & 0xFFFF
        if mixed & 0x8000:
            crc ^= 0x1021
        value = (value << 1) & 0xFFFF
    return crc


_CRC_TABLE = tuple(_crc_table_entry(b) for b in range(256))


def xantech_crc16(data: bytes, crc: int = 0) -> int:
    """CRC-CCITT (0x1021, init 0) in non-augmented form, as CXTCrc::Compute16 does it.

    Not XMODEM: xantech_crc16(msg + b"\\0\\0") == XMODEM(msg).
    """
    for b in data:
        t = _CRC_TABLE[crc >> 8]
        crc = (((t >> 8) ^ (crc & 0xFF)) << 8) | (b ^ (t & 0xFF))
    return crc
