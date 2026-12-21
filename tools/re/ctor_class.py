"""For each function address, find vftable stores and name the class via MSVC RTTI."""
import re
import struct
import subprocess
import sys
from pathlib import Path

path, *addrs = sys.argv[1:]
data = Path(path).read_bytes()
pe = struct.unpack_from("<I", data, 0x3C)[0]
nsec = struct.unpack_from("<H", data, pe + 6)[0]
optsize = struct.unpack_from("<H", data, pe + 20)[0]
base = struct.unpack_from("<I", data, pe + 24 + 28)[0]
secs = []
for i in range(nsec):
    o = pe + 24 + optsize + 40 * i
    vsize, va, rsize, raw = struct.unpack_from("<IIII", data, o + 8)
    secs.append((va, max(vsize, rsize), raw))
def rd(va, n=4):
    rva = va - base
    for s_va, size, raw in secs:
        if s_va <= rva < s_va + size:
            return data[raw + rva - s_va: raw + rva - s_va + n]
    return None
def u32(va):
    b = rd(va)
    return struct.unpack("<I", b)[0] if b else None
def name_of(vft):
    col = u32(vft - 4)
    if not col:
        return None
    td = u32(col + 12)
    if not td:
        return None
    raw = rd(td + 8, 120)
    return raw.split(b"\0")[0].decode(errors="replace") if raw else None
for arg in addrs:
    a = int(arg, 16)
    out = subprocess.run(["/opt/homebrew/opt/binutils/bin/objdump", "-d", "-M", "intel",
        f"--start-address={a:#x}", f"--stop-address={a+0x120:#x}", path],
        capture_output=True, text=True, check=True).stdout
    names = []
    for m in re.finditer(r"mov\s+DWORD PTR \[\w+(?:\+0x[0-9a-f]+)?\],0x(1[0-9a-f]{7})", out):
        n = name_of(int(m.group(1), 16))
        if n and n not in names:
            names.append(n)
    print(f"{a:#x}: {names}")
