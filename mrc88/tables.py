"""Dragon's generic table serializer (base.dll CDEPXTBuilder / CDEPXTBaseTable).

A table is a header (CDEPXTBaseTable::BuildTableHeader or the table's override), then its
records in insertion order. Multi-byte values
are big-endian (CreateTables calls SetBigEndian(false), which in this code base means
high byte first). A record that points at a record in another table writes that record's
byte offset in its own table, header included, as a u16 (0 for "none"). Tables are built in
builder-index order, so a reference must point at a table with a lower index.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

# CDEPrjBuilderMrc88::CreateTables builder index -> (wire id, record class).
TABLES: dict[int, tuple[str, str]] = {
    0x00: ("E", "CmdHeader"),
    0x01: ("H", "CmdData"),
    0x02: ("D", "Macro"),
    0x03: ("K", "Triggers"),
    0x04: ("J", "PowerManagement"),
    0x05: ("L", "Explicit"),
    0x06: ("G", "Rc68"),
    0x07: ("F", "Rc68Zone"),
    0x08: ("C", "GTL"),
    0x09: ("B", "Page"),
    0x0A: (":", "IconSet"),
    0x0B: (";", "IconZoneUsage"),
    0x0C: ("<", "ZneSrcPageMap"),
    0x0D: ("=", "ZneSrcPageMapOffset"),
    0x0E: ("A", "Keypad"),
    0x0F: ("M", "Zone"),
    0x10: ("I", "Tier2"),
    0x11: ("\xb1", "Options"),  # sent under ')' with id 0xB1, not under '"'
}
HEADERLESS = frozenset({0x10, 0x11})
VERSIONS = {0x01: 3, 0x09: 2}  # every other table is version 1, as seen in Dragon's output


def _header(index: int, version: int, records: int) -> bytes:
    """BuildTableHeader per table (vtable slot 5): the base [version, 0, u16 count], or an
    override in ProjectMrc88.dll."""
    if index in (0x03, 0x05):  # Triggers, Explicit ($1002DB50)
        return bytes((version, 0))
    if index in (0x04, 0x06, 0x07, 0x0F):  # PwrMgt, Rc68, Rc68Zone, Zone ($1002CCF0)
        if records > 0xFF:
            raise TableError(f"table {index:#04x} has {records} records; its count is one byte")
        return bytes((version, 0, records))
    if index == 0x0E:  # Keypad ($1002B6F0): one record covers 4 keypads
        records *= 4
    base = bytes((version, 0)) + records.to_bytes(2, "big")
    if index == 0x08:  # GTL ($100291F0)
        return base + b"\x00"
    if index == 0x0A:  # IconSet ($100294C0)
        return base + b"\x02\x00"
    return base


class TableError(Exception):
    """A table was built in an order or with values Dragon's serializer cannot produce."""


class Record:
    """Base for table records. Subclasses are frozen dataclasses (equality = Dragon's
    operator==, used to de-duplicate) that write themselves with encode()."""

    def encode(self, out: Writer) -> None:
        raise NotImplementedError


@dataclass
class Writer:
    offsets: dict[int, int]  # id(record) -> byte offset, for records already laid out
    data: bytearray = field(default_factory=bytearray)

    def u8(self, value: int) -> None:
        if not 0 <= value <= 0xFF:
            raise TableError(f"{value} does not fit in a byte")
        self.data.append(value)

    def u16(self, value: int) -> None:
        if not 0 <= value <= 0xFFFF:
            raise TableError(f"{value} does not fit in 16 bits")
        self.data += value.to_bytes(2, "big")

    def raw(self, data: bytes | Iterable[int]) -> None:
        self.data += bytes(data)

    def ref(self, record: Record | None) -> None:
        if record is None:
            self.u16(0)
            return
        try:
            self.u16(self.offsets[id(record)])
        except KeyError:
            raise TableError(f"{type(record).__name__} referenced before its table was built") from None


class Table:
    def __init__(self, index: int, version: int | None = None) -> None:
        if index not in TABLES:
            raise TableError(f"unknown builder table {index:#04x}")
        self.index = index
        self.wire_id, self.name = TABLES[index]
        self.version = VERSIONS.get(index, 1) if version is None else version
        self.header = index not in HEADERLESS
        self.records: list[Record] = []
        self._by_value: dict[Record, Record] = {}

    def add(self, record: Record, dedupe: bool = True) -> Record:
        """CDEPXTBaseTable::AddRecord: with dedupe, an equal record already in the table is
        returned instead of adding a copy."""
        if dedupe and record in self._by_value:
            return self._by_value[record]
        self.records.append(record)
        self._by_value.setdefault(record, record)
        return record

    def build(self, offsets: dict[int, int]) -> bytes:
        """Serialize, recording each record's offset in `offsets` for later tables."""
        out = Writer(offsets)
        if self.header:
            out.raw(_header(self.index, self.version, len(self.records)))
        for record in self.records:
            offsets[id(record)] = len(out.data)
            record.encode(out)
        return bytes(out.data)


def build_tables(tables: Iterable[Table]) -> dict[str, bytes]:
    """Build in builder-index order (CDEPXTBuilder keeps its tables in a std::map)."""
    offsets: dict[int, int] = {}
    built: dict[str, bytes] = {}
    for table in sorted(tables, key=lambda t: t.index):
        built[table.wire_id] = table.build(offsets)
    return built
