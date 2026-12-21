"""Search UTF-16 and ASCII strings in every .dll/.exe in a folder: scan.py DIR REGEX."""
from __future__ import annotations
import re
import sys
from pathlib import Path
pat = re.compile(sys.argv[2], re.I)
for p in sorted(Path(sys.argv[1]).iterdir()):
    if not p.is_file() or p.suffix.lower() not in (".dll", ".exe"):
        continue
    d = p.read_bytes()
    hits = set()
    for m in re.finditer(rb"(?:[\x20-\x7e]\x00){5,}", d):
        s = m.group().decode("utf-16le")
        if pat.search(s):
            hits.add(s)
    for m in re.finditer(rb"[\x20-\x7e]{5,}", d):
        s = m.group().decode()
        if pat.search(s):
            hits.add(s)
    if hits:
        print(f"== {p.name}")
        for h in sorted(hits)[:25]:
            print("   ", h[:110])
