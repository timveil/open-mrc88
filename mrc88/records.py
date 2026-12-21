"""Record encoders for the MRC88 keypad tables, ported from each record's BuildTable.

Only the byte layout is certain here. Which project data fills each field comes from
CDEPrjBuilderMrc88::Build* and Dragon's page model (CDETxnManager), not yet ported.
"""
from __future__ import annotations

from dataclasses import dataclass

from .tables import Record, TableError, Writer


@dataclass(frozen=True)
class GtlRecord(Record):
    """Table 'C' ($10029220): u16 count, count x u16 key, count x u16 ref."""

    entries: tuple[tuple[int, Record], ...]

    def encode(self, out: Writer) -> None:
        out.u16(len(self.entries))
        for key, _ in self.entries:
            out.u16(key)
        for _, target in self.entries:
            out.ref(target)


@dataclass(frozen=True)
class PageRecord(Record):
    """Table 'B' ($1002BDB0): u8 count, count x u8 key, count x u16 ref -> 'C'."""

    entries: tuple[tuple[int, GtlRecord], ...]

    def encode(self, out: Writer) -> None:
        out.u8(len(self.entries))
        for key, _ in self.entries:
            out.u8(key)
        for _, gtl in self.entries:
            out.ref(gtl)


@dataclass(frozen=True)
class KeypadRecord(Record):
    """Table 'A' ($1002B740): u8 4, bytes 0 1 2 3, then the page list four times over,
    with no count (the serializer loops 4 times over the same list)."""

    pages: tuple[PageRecord, ...]

    def encode(self, out: Writer) -> None:
        out.u8(4)
        out.raw(range(4))
        for _ in range(4):
            for page in self.pages:
                out.ref(page)


@dataclass(frozen=True)
class ZoneRecord(Record):
    """Table 'M' ($1002D040): u16 ref -> 'A', or 0 when the zone has no keypad."""

    keypad: KeypadRecord | None

    def encode(self, out: Writer) -> None:
        out.ref(self.keypad)


@dataclass(frozen=True)
class CmdHeaderRecord(Record):
    """Table 'E' (CDEPrjTableCmdHeaderMrc): length, then the routing bytes built by
    CDEPrjFirmwareCmdHeaderMrc (type field, two output bytes)."""

    routing: bytes

    def encode(self, out: Writer) -> None:
        out.u8(len(self.routing))
        out.raw(self.routing)


@dataclass(frozen=True, eq=False)
class CmdDataRecord(Record):
    """Table 'H' ($100285E0): u16 length, little-endian unlike the rest of the table, then the
    command type byte and its payload.

    `ir` is the IR code or RS-232 string the record was built from, if any. Dragon's
    CRecord::operator== ($1001D2C0) compares only that (CBaseIR::operator==: same non-empty
    bytes), so records of different command types or toggle flags but the same IR are shared.
    Records without one compare by `identity` when given (the command's own fields, for amp
    commands), else by content."""

    command: bytes
    ir: bytes | None = None
    identity: tuple[object, ...] | None = None

    def _key(self) -> tuple[object, ...]:
        if self.ir is None:
            return ("command", self.identity if self.identity is not None else self.command)
        if not self.ir:  # an empty CBaseIR equals nothing, not even another empty one
            return ("empty", id(self))
        return ("ir", self.ir)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, CmdDataRecord) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash(self._key())

    def encode(self, out: Writer) -> None:
        if len(self.command) > 0xFFFF:
            raise TableError(f"command of {len(self.command)} bytes")
        out.raw(len(self.command).to_bytes(2, "little"))
        out.raw(self.command)


@dataclass(frozen=True)
class MacroRecord(Record):
    """Table 'D' (CDEPrjTableMacroMrc, $1001DC90): u8 count, then per command u16 ref -> 'E'
    and u16 ref -> 'H'."""

    commands: tuple[tuple[CmdHeaderRecord, CmdDataRecord], ...]

    def encode(self, out: Writer) -> None:
        out.u8(len(self.commands))
        for header, data in self.commands:
            out.ref(header)
            out.ref(data)


@dataclass(frozen=True)
class Rc68Record(Record):
    """Table 'G' ($10028AF0): u8 count, count x u8 RC68 code, count x u16 ref -> 'D'."""

    entries: tuple[tuple[int, MacroRecord], ...]

    def encode(self, out: Writer) -> None:
        out.u8(len(self.entries))
        for code, _ in self.entries:
            out.u8(code)
        for _, macro in self.entries:
            out.ref(macro)


@dataclass(frozen=True)
class Rc68ZoneRecord(Record):
    """Table 'F' ($1002D040, shared with 'M'): u16 ref -> 'G', or 0."""

    rc68: Rc68Record | None

    def encode(self, out: Writer) -> None:
        out.ref(self.rc68)


@dataclass(frozen=True)
class TriggersRecord(Record):
    """Table 'K' ($1002DB90): u8 n1+n2, the n1 and n2 sense keys, then four lists of u16 refs
    -> 'D'. BuildTriggerTable always adds one record and only fills it from SenseSetup trigger
    macros, which the builder refuses, so this is the empty record: one byte, 0."""

    def encode(self, out: Writer) -> None:
        out.u8(0)


@dataclass(frozen=True)
class PowerManagementRecord(Record):
    """Table 'J' (projectmrc.dll $1001E060): u16 ref -> 'D', or 0."""

    macro: MacroRecord | None

    def encode(self, out: Writer) -> None:
        out.ref(self.macro)


TIER2_ZONES = 8
TIER2_SOURCES = 8
TIER2_BYTES = TIER2_ZONES * TIER2_SOURCES * 3


@dataclass(frozen=True)
class Tier2Record(Record):
    """Table 'I' ($1002D6F0): 8 zones x 8 sources x a 3-byte button bitmap, no header."""

    bitmaps: bytes

    def encode(self, out: Writer) -> None:
        if len(self.bitmaps) != TIER2_BYTES:
            raise TableError(f"Tier2 record of {len(self.bitmaps)} bytes; expected {TIER2_BYTES}")
        out.raw(self.bitmaps)


OPTIONS_BYTES = 0xF5


@dataclass(frozen=True)
class OptionsRecord(Record):
    """Options table (id 0xB1, CDEPrjFirmwareOptionsMrc88): one 245-byte block, no header.
    The layout is in build.py, which fills it."""

    data: bytes

    def encode(self, out: Writer) -> None:
        if len(self.data) != OPTIONS_BYTES:
            raise TableError(f"Options record of {len(self.data)} bytes; expected {OPTIONS_BYTES}")
        out.raw(self.data)


@dataclass(frozen=True)
class IconSetRecord(Record):
    """Table ':' (CDEPrjTableIconSetMrc88::CRecord::BuildTable): top data, then bottom data
    (see icons.py), 256 bytes each."""

    top: bytes
    bottom: bytes

    def encode(self, out: Writer) -> None:
        out.raw(self.top)
        out.raw(self.bottom)


@dataclass(frozen=True)
class IconZoneUsageRecord(Record):
    """Table ';' ($1002AE70): u8 count, count x u16 ref -> ':'. A zone's icon sets; an index
    into this list is a page's icon set position."""

    icon_sets: tuple[IconSetRecord, ...]

    def encode(self, out: Writer) -> None:
        out.u8(len(self.icon_sets))
        for icon_set in self.icon_sets:
            out.ref(icon_set)


@dataclass(frozen=True)
class ZoneSourcePageRecord(Record):
    """Table '<' ($10030930): u8 count, then (u8 icon set position, u8 page ID) per page a
    source button leads to."""

    entries: tuple[tuple[int, int], ...]

    def encode(self, out: Writer) -> None:
        out.u8(len(self.entries))
        for position, page_id in self.entries:
            out.u8(position)
            out.u8(page_id)


@dataclass(frozen=True)
class ZoneSourcePageOffsetRecord(Record):
    """Table '=': u16 ref -> '<', one per zone and source button."""

    record: ZoneSourcePageRecord

    def encode(self, out: Writer) -> None:
        out.ref(self.record)
