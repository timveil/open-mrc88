"""Recompute the 8-byte answer to '+' (checksums) from the data sent to the unit.

Firmware v2.27, page 2: $B5CA checksums the macro tables, $B812 the project backup. Both use
the framing CRC (page 3 $AFF9/$AFB6/$AF75 = xantech_crc16) chained across regions. The '"'
handler ($ECA3) stores table 'A'..'M' as received, recording each one's address and length
in $662C-$665C; $B5CA walks those regions in its own order, not the order Dragon sends them.
"""
from __future__ import annotations

import struct

from .crc import xantech_crc16
from .recovery import RECOVERY_BLOCK_SIZE

# Regions summed before and after $B5CA complements the running CRC.
PROJECT_CRC_FIRST = "MABC"
PROJECT_CRC_SECOND = "JKLFGDEI"
# Table 'H' (bank 2/3, up to 2 x $5F00 bytes) gets its own CRC.
LARGE_TABLE = "H"
MACRO_TABLE_IDS = frozenset(PROJECT_CRC_FIRST + PROJECT_CRC_SECOND + LARGE_TABLE)


def project_crc(tables: dict[str, bytes]) -> int:
    unknown = set(tables) - MACRO_TABLE_IDS
    if unknown:
        raise ValueError(f"not MRC88 macro table ids: {sorted(unknown)}")
    crc = 0
    for table_id in PROJECT_CRC_FIRST:
        crc = xantech_crc16(tables.get(table_id, b""), crc)
    crc ^= 0xFFFF
    for table_id in PROJECT_CRC_SECOND:
        crc = xantech_crc16(tables.get(table_id, b""), crc)
    return crc


def backup_crcs(backup: bytes) -> tuple[int, int]:
    """CRCs of the two '&' blocks as the unit stores them (an empty block gives 0)."""
    return xantech_crc16(backup[:RECOVERY_BLOCK_SIZE]), xantech_crc16(backup[RECOVERY_BLOCK_SIZE:])


def expected_checksums(tables: dict[str, bytes], backup: bytes) -> bytes:
    """The 8 bytes '+' should return: project, table H, backup block 1, backup block 2,
    each a big-endian u16 (the handler at $F458 swaps the bytes of each result)."""
    return struct.pack(
        ">4H", project_crc(tables), xantech_crc16(tables.get(LARGE_TABLE, b"")), *backup_crcs(backup)
    )


def describe(checksums: bytes) -> dict[str, int]:
    if len(checksums) != 8:
        raise ValueError(f"expected 8 bytes, got {len(checksums)}")
    names = ("project tables", "table H", "backup block 1", "backup block 2")
    return dict(zip(names, struct.unpack(">4H", checksums), strict=True))
