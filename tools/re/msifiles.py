"""Map MSI File-table keys to real file names using 7z-extracted table streams."""
from __future__ import annotations
import struct
import sys
from pathlib import Path

def strings(dirp: Path) -> tuple[list[str], int]:
    pool = (dirp / "!_StringPool").read_bytes()
    data = (dirp / "!_StringData").read_bytes()
    w = struct.unpack(f"<{len(pool)//2}H", pool)
    refsize = 3 if w[1] & 0x8000 else 2
    out, i, off = [""], 1, 0
    while i < len(w) // 2:
        ln, refs = w[i*2], w[i*2+1]
        if ln == 0 and refs == 0:
            out.append("")
            i += 1
            continue
        if ln == 0:
            ln = (w[i*2+3] << 16) + w[i*2+2]
            i += 2
        else:
            i += 1
        out.append(data[off:off+ln].decode("cp1252"))
        off += ln
    return out, refsize

def main(dirp: Path, extracted: Path) -> None:
    s, rs = strings(dirp)
    raw = (dirp / "!File").read_bytes()
    widths = [rs, rs, rs, 4, rs, rs, 2, 2]
    n = len(raw) // sum(widths)
    cols, off = [], 0
    for wd in widths:
        cols.append([int.from_bytes(raw[off+r*wd:off+(r+1)*wd], "little") for r in range(n)])
        off += n * wd
    for r in range(n):
        key, name = s[cols[0][r]], s[cols[2][r]]
        long = name.split("|")[-1]
        if any(t in long.lower() for t in ("mrc88", ".fdl", ".bin")):
            p = extracted / key
            print(f"{long:28} {cols[3][r]-0x80000000:>9}  {key}  {'present' if p.exists() else 'MISSING'}")
if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
