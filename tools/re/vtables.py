"""Print vtable entries for MSVC classes whose RTTI name matches a regex."""
import re
import struct
import sys
from pathlib import Path

path, pattern = sys.argv[1], re.compile(sys.argv[2])
data = Path(path).read_bytes()
pe = struct.unpack_from("<I", data, 0x3C)[0]
nsec = struct.unpack_from("<H", data, pe + 6)[0]
optsize = struct.unpack_from("<H", data, pe + 20)[0]
base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
secs = []
for i in range(nsec):
    o = pe + 24 + optsize + 40 * i
    name = data[o:o+8].rstrip(b"\0").decode()
    vsize, va, rsize, raw, = struct.unpack_from("<IIII", data, o + 8)
    chars = struct.unpack_from("<I", data, o + 36)[0]
    secs.append((name, va, max(vsize, rsize), raw, chars))
def off(va):
    rva = va - base
    for _, s_va, size, raw, _ in secs:
        if s_va <= rva < s_va + size:
            return raw + rva - s_va
    return None
def is_code(va):
    rva = va - base
    return any(s_va <= rva < s_va + size and chars & 0x20000000 for _, s_va, size, _, chars in secs)
def u32(va):
    o = off(va)
    return struct.unpack_from("<I", data, o)[0] if o is not None else None
for m in re.finditer(rb"\.\?AV[\w@?$]+@@", data):
    name = m.group().decode()
    if not pattern.search(name):
        continue
    td = base + next(s_va + m.start() - 8 - raw for _, s_va, size, raw, _ in secs if raw <= m.start() - 8 < raw + size)
    for col_m in re.finditer(re.escape(struct.pack("<I", td)), data):
        col = col_m.start() - 12
        if struct.unpack_from("<I", data, col)[0] != 0:
            continue
        col_va = base + next(s_va + col - raw for _, s_va, size, raw, _ in secs if raw <= col < raw + size)
        for ref in re.finditer(re.escape(struct.pack("<I", col_va)), data):
            vt = base + next(
                s_va + ref.start() + 4 - raw for _, s_va, size, raw, _ in secs if raw <= ref.start() < raw + size
            )
            entries = []
            while True:
                e = u32(vt + 4 * len(entries))
                if e is None or not is_code(e):
                    break
                entries.append(e)
            off_in = struct.unpack_from("<I", data, col + 4)[0]
            print(f"{name} vft={vt:#x} this+{off_in} " + " ".join(f"{e:#x}" for e in entries))
