"""Lay out files extracted from an MSI cabinet the way the MSI would install them.

msilayout.py TABLES_DIR EXTRACTED_DIR DEST_DIR
TABLES_DIR holds the 7z-extracted table streams (!_StringPool, !Directory, ...), and
EXTRACTED_DIR the cabinet's files, named by File-table key. Files are copied to
DEST_DIR/<install path>, where the path starts at a standard folder name such as
ProgramFilesFolder. No custom actions, registry or COM registration are applied.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

# python3 -I (required for vendor input) leaves the script's own folder off sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from msifiles import strings


def table(dirp: Path, name: str, kinds: str, pool_ref: int) -> list[list[int]]:
    """Read a column-major MSI table; kinds has 's' (string ref), 'i' (i2) or 'l' (i4)."""
    widths = [pool_ref if k == "s" else 2 if k == "i" else 4 for k in kinds]
    raw = (dirp / f"!{name}").read_bytes()
    rows = len(raw) // sum(widths)
    columns, offset = [], 0
    for width in widths:
        columns.append([int.from_bytes(raw[offset + r * width : offset + (r + 1) * width], "little")
                        for r in range(rows)])
        offset += rows * width
    return [list(row) for row in zip(*columns, strict=True)]


def long_name(value: str) -> str:
    target = value.split(":", maxsplit=1)[0]
    return target.split("|")[-1]


def main(tables: Path, extracted: Path, dest: Path) -> None:
    pool, ref = strings(tables)
    directories = {
        pool[d]: (pool[parent], long_name(pool[default]))
        for d, parent, default in table(tables, "Directory", "sss", ref)
    }

    def path_of(key: str) -> Path:
        parts = []
        while key and key != "TARGETDIR":
            parent, name = directories[key]
            if parent in ("", "TARGETDIR"):
                parts.append(key)  # a standard folder such as ProgramFilesFolder
                break
            if name not in (".", ""):
                parts.append(name)
            key = parent
        return Path(*reversed(parts)) if parts else Path(".")

    components = {pool[c]: pool[d] for c, _, d, *_ in table(tables, "Component", "sssiss", ref)}
    copied = missing = 0
    for key, component, name, *_ in table(tables, "File", "ssslssii", ref):
        source = extracted / pool[key]
        target = dest / path_of(components[pool[component]]) / long_name(pool[name])
        if not source.exists():
            missing += 1
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        copied += 1
    print(f"copied {copied} files, {missing} not in {extracted}")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))
