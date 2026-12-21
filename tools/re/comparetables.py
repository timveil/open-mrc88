"""Compare mrc88.build's tables for a project with the ones Dragon wrote for it.

comparetables.py PROJECT.ddp TABLE_DIR
TABLE_DIR holds Dragon's <Name>Mrc88_1.tbl<n> files (tools/harness/capture-tables.sh).
Exits 1 if any table differs.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from mrc88.build import build_project
from mrc88.ddp import load_ddp

DRAGON_NAMES = {
    "E": "CmdHeader", "H": "CmdData", "D": "Macro", "G": "Rc68", "F": "Rc68Jump",
    "C": "GTL", "B": "Page", "A": "Keypad", "M": "Zone",
    "K": "Triggers", "J": "PwrMgt", "L": "Explicit", "I": "Tier2", "\xb1": "Options",
    ":": "IconSet", ";": "IconZoneUsage", "<": "ZneSrcPage", "=": "ZneSrcPageOffSet",
}


def main(project: Path, table_dir: Path) -> int:
    built = build_project(load_ddp(project))
    differ = 0
    for wire, name in DRAGON_NAMES.items():
        matches = list(table_dir.glob(f"{name}Mrc88_1.tbl*"))
        if len(matches) != 1:
            print(f"{wire} {name:10} expected one {name}Mrc88_1.tbl* file, found {len(matches)}")
            differ += 1
            continue
        reference, ours = matches[0].read_bytes(), built[wire]
        if ours == reference:
            print(f"{wire} {name:10} match ({len(reference)} bytes)")
            continue
        differ += 1
        pairs = enumerate(zip(ours, reference, strict=False))
        at = next((i for i, (a, b) in pairs if a != b), min(len(ours), len(reference)))
        print(f"{wire} {name:10} differs: Dragon {len(reference)} bytes, ours {len(ours)}, first at {at:#x}")
        print(f"    Dragon {reference[max(0, at - 8):at + 16].hex(' ')}")
        print(f"    ours   {ours[max(0, at - 8):at + 16].hex(' ')}")
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
