"""Extract files from an InstallShield setup.exe overlay ("InstallShield\0" stream format)."""
from __future__ import annotations
import struct
import sys
from pathlib import Path

MAGIC = bytes([0x13, 0x35, 0x86, 0x07])

def decode(data: bytes, name: bytes, chunked: bool) -> bytes:
    key = bytes(c ^ MAGIC[i % 4] for i, c in enumerate(name))
    out = bytearray(len(data))
    for i, b in enumerate(data):
        k = key[(i % 1024 if chunked else i) % len(key)]
        out[i] = ~(k ^ (((b << 4) | (b >> 4)) & 0xFF)) & 0xFF
    return bytes(out)

def main(exe: Path, dest: Path) -> None:
    d = exe.read_bytes()
    off = d.rindex(b"InstallShield\x00")
    count = struct.unpack_from("<H", d, off + 14)[0]
    pos = off + 46
    dest.mkdir(parents=True, exist_ok=True)
    for _ in range(count):
        name = d[pos:pos + 260].split(b"\x00")[0]
        flags, _x3, length = struct.unpack_from("<III", d, pos + 260)
        pos += 312
        raw = d[pos:pos + length]
        pos += length
        data = decode(raw, name, chunked=bool(flags & 4)) if flags & 6 else raw
        (dest / name.decode()).write_bytes(data)
        print(f"{flags:#x} {length:>11,} {name.decode()}  magic={data[:8].hex()}")

if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
