"""Our own RAM program that reads the unit's program flash, for `verify`.

The source and its protocol are in tools/hc11/flash_reader.s. The firmware loads it the way it
loads Xantech's updater, but it has no code that writes flash.
"""
from __future__ import annotations

from pathlib import Path

from .fdl import EXTERNAL_RAM, FdlFile, Segment

# The firmware whose state and addresses the program relies on; no other version was tested.
READER_FIRMWARE = "2.27"

READ_COMMAND = ord("R")
READ_BLOCK = 4096  # bytes per command: long enough that the echoed header costs little

# tools/hc11/flash_reader.s, assembled with GNU as (m68hc11).
PROGRAM = bytes.fromhex(
    "0f8e63ffce60008640b770e3c6fff770e41e0a2026f670e4bd70c3bd70ca2523c1ff2710c1a526e4b670e481"
    "5a26ddbd70c32016c65af770e420d6c6fff770e4bd70ca7a70e326c920688640b770e38d792556c1ff2759c1"
    "5226f48d668d7d2548c407f770e58d74253fca80f770e68d6b2536f770e78d64252ff770e88d5d2528f770e9"
    "f66471c4f8fa70e5f7000018fe70e6fc70e827b2830001fd70e818e6008d20180826ec20a17a70e326a12002"
    "8d111f2e40fcf66471c4f8ca03f700007e80001f2e80fce72f3918ce00001e2e2006180926f80d39e62f0c39"
    "8dec25028de13900000000000000"
)
# '*' ignores the page for a RAM address; 3 is what Xantech's updater file says.
FLASH_READER = FdlFile(Path("flash_reader"), (Segment(3, EXTERNAL_RAM, PROGRAM),))
