# MRC88 project (keypad programming) transfer

How Universal Dragon 2.3.36 sends a project (zones, keypad pages and buttons, macros, IR
codes, icons) to an MRC88. Read from decompiled `projectmrc88.dll`, `projectmrc44.dll` and
`projectmrc.dll` (**[code]**) and the v2.27 firmware dispatcher (**[fw]**); **[unit]** marks what was seen on a real
unit. Framing primitives
(SendAndVerify, Handshake, Sequence, chunked SendData with CRC, EndSync) are described in
[mrc88-firmware-protocol.md](mrc88-firmware-protocol.md).

## Project files (`.ddp`)

Plain XML (`<DragonDropIR Version="4" DragonVersion="2.3.x">`), CRLF, images embedded as
base64. Samples ship in the installer: `Xantech_MRC88.ddp`, `MRC88Project.ddp`.

| Path (under `/DragonDropIR/Project`) | Meaning |
|---|---|
| `Zone` (×8) | zone name, preamp volume, paging action |
| `Zone/Keypad` | keypad address, backlight, group code, RS-232 router; `UniversalPage/PageContext@RefID` → its root page |
| `Zone/RC68List/RC68/Macro` | RC68 IR-code → macro bindings |
| `Library/PageContext/Item` | a keypad page (tier); lists the `GTLView`s on it |
| `Library/GTLView/Item` | a keypad button/graphic: coordinates, hotspot, graphics, keywords |
| `Library/GTLView/Item/GTL/Item/Macro/Command` | the button's macro: commands (`Type`, `AmpCmd`, `Brand`/`Component`/`Name`), `IR/Data` (base64), `RoutingInfo/OutputList`, page navigation (`PageContext@RefID`) |
| `Library/Graphic/Item` | graphics: colors, font, text, `ImageData` |
| `Options`, `SenseSetup` | system options, power management, triggers |

## Transfer sequence **[code]**

`CDEXferMRC44::TransferProjectInternal` → `CDEXferMRC88::TransferProjectRecoveryData`, then
`CDEXferMRC44::TransferProject`. `RequestHigherBaudRate` is an empty function on the MRC, so
everything runs at 9600 baud.

```
# 1. Project recovery copy (lets Dragon read the project back from the unit)
Handshake
Sequence('&'):
    SendAndVerify(0x83); SendAndVerify(0x84)
    SendAndVerify(0x81); SendData(recovery[0:0xBE00])
    if more than 0xBE00 bytes: SendAndVerify(0x82); SendData(recovery[0xBE00:])
EndSync
# Recovery data is the project saved as format 2, zipped (see "Project backup format"); 1 or 2
# blocks, else TransferProjectRecoveryData returns 0x20000 and nothing more is sent.

# 2. Project
Handshake
Sequence('"'):                      # device may take up to 90 s to echo (memory prep)
    for (builder_table, id) in MACRO_TABLES:
        SendTable(table_bytes, id)  # = SendAndVerify(id); SendData(table_bytes)
Sequence(')'):                      # device may take up to 90 s to echo
    SendTable(options_table, 0xB1)  # options table type 0x11
Sequence('!'):
    for (builder_table, id) in ICON_TABLES:
        SendTable(table_bytes, id)
EndSync
```

Table lists, from the `CDEXferMRC88` constructor (`TableInfoType(builder index, wire id)`):

| Sequence | Builder table → wire id (in send order) |
|---|---|
| `'"'` macro | `0x0F→'M'` `0x0E→'A'` `0x09→'B'` `0x08→'C'` `0x07→'F'` `0x06→'G'` `0x05→'L'` `0x04→'J'` `0x03→'K'` `0x02→'D'` `0x10→'I'` `0x01→'H'` `0x00→'E'` |
| `'!'` icons | `0x0A→':'` `0x0B→';'` `0x0C→'<'` `0x0D→'='` |

Firmware cross-check **[fw]**: the session dispatcher (page 2 `$E952`) has handlers for
`'!'`, `'"'`, `'&'` and `')'`, each echoing the command first. `'!'`, `'"'` and `')'` set flags
that are acted on when the session ends (applying the new project).

## Table formats **[code]**

`CDEPrjBuilderMrc88` compiles the XML into tables using the generic serializer in `base.dll`
(`CDEPXTBuilder`, `CDEPXTBaseTable`, `CDEPXTDataTable`); Python port: `mrc88/tables.py`.

- **Header** (`CDEPXTBaseTable::BuildTableHeader` and the overrides in `ProjectMrc88.dll`;
  `mrc88/tables._header`; verified against Dragon's output for both sample projects):
  - `[version, 0x00, u16 count]`: `E`, `H`, `D`, `B`, `;`, `<`, `=`.
  - the same, then `0x00`: `C` (`$100291F0`).
  - the same, then `02 00`: `:` (`$100294C0`, `PushData(0x200)`).
  - the same, with count = records × 4 (one record covers 4 keypads): `A` (`$1002B6F0`).
  - `[version, 0x00, u8 count]`: `J`, `G`, `F`, `M` (`$1002CCF0`).
  - `[version, 0x00]`: `K`, `L` (`$1002DB50`).
  - none: `I` and Options.
  - `version` is 1 except `B` (2) and `H` (3).
- **Byte order**: big-endian (`CreateTables` calls `SetBigEndian(false)`, which here means
  high byte first; the `CDEPXTDataTable` default is the opposite).
- **References**: a record pointing into another table writes the target record's byte
  offset in its table, header included (`CBaseRecordType::BuildTable` stores it at +0x34;
  `GetTableIndex` returns it). 0 means none.
- **De-duplication**: `AddRecord(record, true)` returns an existing equal record
  (`operator==`) instead of adding a copy.
- **Build order**: ascending builder index (the builder keeps a `std::map`), so references
  only point at lower-numbered tables.

| Index | Wire | Class (`CDEPrjTable…`) | Record layout (from each record's `BuildTable`) |
|---|---|---|---|
| 0x00 | `E` | `CmdHeaderMrc` | u8 length (3), type field, two output bytes; see "Commands" |
| 0x01 | `H` | `CmdDataMrc88` | u16 length **little-endian**, then u8 command type + payload; see "Commands" |
| 0x02 | `D` | `MacroMrc` | u8 n, then per command: u16 ref → `E`, u16 ref → `H` |
| 0x03 | `K` | `TriggersMrc88` | u8 n1+n2, n1 u8 keys, n2 u8 keys, then u16 refs: n1, n2 (first macro set), n1, n2 (second set). Never referenced (no offset recorded) |
| 0x04 | `J` | `PowerManagementMrc88` | u16 ref → `D` or 0 |
| 0x05 | `L` | `ExplicitMrc88` | u8 n, n × u8 key, n × u16 ref |
| 0x06 | `G` | `Rc68Mrc88` | same layout as `L` (RC68 code → macro) |
| 0x07 | `F` | `Rc68ZoneMrc88` | u16 ref → `G` or 0 |
| 0x08 | `C` | `GTLMrc88` | u16 n, n × u16 button key, n × u16 ref → `D` (macro 2 under key + 0x20), keys ascending |
| 0x09 | `B` | `PageMrc88` | u8 n, n × u8 page ID, n × u16 ref → `C`, IDs ascending |
| 0x0A | `:` | `IconSetMrc88` | header + `02 00`; 256 bytes top data, 256 bytes bottom data; see "Source icons" |
| 0x0B | `;` | `IconZoneUsageMrc88` | u8 n, n × u16 ref → `:` |
| 0x0C | `<` | `ZneSrcPageMapMrc88` | u8 n, n × (u8 icon set position, u8 page ID) |
| 0x0D | `=` | `ZneSrcPageMapOffsetMrc88` | u16 ref → `<` |
| 0x0E | `A` | `KeypadMrc88` | u8 4, bytes 0 1 2 3, then the u16 ref → `B` four times |
| 0x0F | `M` | `ZoneMrc88` | u16 ref → `A` or 0 |
| 0x10 | `I` | `Tier2Mrc88` | no header; one record: 8 zones × 8 sources × a 3-byte button bitmap (`$1002D6F0`); see "Tier2" |
| 0x11 | `0xB1` | `OptionsMrc88` | no header; raw bytes from `CDEPrjFirmwareOptionsMrc88::BuildFirmwareData` |

### Reference tables

`tools/harness` runs Dragon under Wine (arm64 container: Hangover with box64, real .NET 2.0
SP2). With the `CreateDebugTables` option set, Dragon compiles a project as soon as it opens
it and writes each table to its program folder as `<Name>Mrc88_1.tbl<record count>`.
The Macro table's size matches the "Macros" figure in Dragon's status bar.

    docker build -t mrc88-dragon-harness tools/harness
    docker run --rm -v mrc88-wine:/wine -v "$NET":/dotnet:ro mrc88-dragon-harness setup-prefix.sh
    docker run --rm -v mrc88-wine:/wine -v "$LAYOUT":/dragon:ro -v "$PREREQ":/prereq:ro \
      mrc88-dragon-harness install-dragon.sh
    docker run --rm -v mrc88-wine:/wine -v "$PROJECTS":/projects:ro -v "$OUT":/work \
      mrc88-dragon-harness capture-tables.sh MyProject.ddp /work/myproject

`$NET` holds `NetFx20SP2_x64.exe`, `$LAYOUT` the output of `tools/re/msilayout.py` for
`Universal Dragon.msi`, and `$PREREQ` the extracted prerequisites MSI (for its VC90 9.0.21022.8
runtime). `run-dragon.sh` starts the GUI instead, with COM1 wired to `python -m mrc88 simulate`.
Known issue: dialogs (including Open) never paint, so drive Dragon through the command line.

`tools/re/comparetables.py PROJECT.ddp DIR` compares `mrc88/build.py` with such a capture.
Three projects match byte for byte in every table (M A B C D E H G F K J L I, Options and the
icon tables `: ; < =`): the two Xantech samples, and the project read back from a real MRC88
(the format-2 backup that `backup` downloads). That one has IR, code-library IR and
RS-232 commands and zone-output routing, and compiling it also reproduces the unit's own
`'+'` checksums.

### Build order **[code, verified against Dragon's output]**

`mrc88/build.py` follows `CDEPrjBuilderMrc88`. A table lists records in the order they were
first added, so the walk order fixes every reference.

- Per zone, in project order: the keypad (below), then the zone record (`M`), then RC68:
  one `G` record of (CommandCode, macro) for the zone's non-empty RC68 macros, and an `F`
  record pointing at it.
- Keypad: `GetSourceGTLs` gives the universal page's buttons keyed by button key. For each
  button that links to a page, in key order, its pages are the targets of its "Go to Page"
  commands (each command's `<PageContext RefID>`, see "Commands"), then its link. Each page
  gets a new GTL record. That holds even when another zone already built the same page. One `B` record maps the page IDs to them, and one `A`
  record points at the `B` record.
- GTL record for a page: if `IncludeUniversal`, the universal buttons in key order first,
  then the page's own buttons in project order. Each button's first `<Macro>` goes under
  its key and the second under key + 0x20. Empty macros are left out.
- Macro: per command, a CmdHeader record, then a CmdData record, or one per IR code for a
  command that has them (see "Commands"). An empty macro (`IsCmdListEmpty`) makes nothing.

Records join a table through `CDEPXTBaseTable::AddRecord(record, dedupe)` (base.dll
`$10022090`, table vtable slot `+0x08`). With `dedupe` it returns an equal record already in
the table (the record's `operator==`) instead of adding the new one; otherwise it appends.
Every call in the two builder DLLs, with its flag: `BuildCmdHeader` (`E`), `BuildCommand`
(`H`), `BuildMacro` (`D`) and `BuildIconSetRecord` (`:`) pass true; the Options, RC68
(`G`, `F`), GTL (`C`), page (`B`), keypad (`A`), zone (`M`), trigger, power-management,
explicit, Tier2 and icon usage and map tables pass false. `BuildMacro` adds the macro last
(`PUSH 1` at `$1000B385`, then the call at `$1000B3BD`), after all its command entries, and
returns the record the table kept, so a GTL, RC68 or trigger record that refers to an equal
macro gets the earlier one. `CDEPrjTableMacroMrc::CRecord::operator==` (`$10004460`)
compares the entry count and then each entry's header and data records by identity, which
the de-duplication of `E` and `H` makes the same as comparing them by value.

### Commands **[code, verified against Dragon's output and a real unit]**

A command's `<IR>` entries are its IR codes, or its strings for RS-232. `BuildMacro`
(`$1000AC70`) gives a command without any one CmdData record, and a command with N of them
N records, one per code (`BuildCommand(command, index)`), each sharing the command's header
and preceded by a `CBaseCommandRepeat` record when `Repeat` is 1-30. `Repeat` on a command
without codes (an amp command, say) is ignored, as is a value above 30. A delay command
(`Type="3"`, `DelayLength` in milliseconds) gives up to two records under its own header:
whole seconds, then the remainder, each left out when 0.

CmdData payload (`H`), after the length: the firmware type, then

- Type 6 (amp): `AmpCmd`, then nothing if it has no `<Parameter>`, else one byte from the
  first (`GetDeviceParameters`, `$1000BF70`; the XML may repeat a value per keypad slot, and
  a command with different values sends the first). By `AmpCmd`: Set Balance (5) sends
  |value|, plus `0x20` when negative; Set Treble (8) and Set Bass (11) send value / 2 + 7,
  an odd value first stepped down by 1 (−14…14 dB in 2 dB steps → 0…14); Select Source (14),
  0x21 and 0x22 send value − 1; every other command, Power (0), Set Volume (2), Mute (15) and
  Go to Page (38) among them, sends the value as is. **[inferred]** By Dragon's name list,
  0x21 and 0x22 are Link and Unlink with Zone, so they take a zone number.
- Type 13 (RS-232, `$1001D4B0`): u8 length, then the string.
- Type 1 (learned IR) and 14 (code-library IR, with `ACode`/`GroupCode`/`FunctionCode`)
  (`$1001D3F0`): `IsToggle()` (the command has exactly two codes), then the code exactly as
  stored in `<Data>` (`CBaseIR` keeps the bytes it loads; its format byte only matters when
  saving). `BuildTable(CommandDataType)` sends types 1, 0x0E, 0x13, 0x16, 0x1A-0x1C, 0x1F
  and 0x22 this way, and `GetFirmwareCommandType` sends 0x1A-0x1C as 1.
- Repeat (`$1001D430`): 5, 0, the count. Delay (`$1001D460`): firmware type 3, 0, seconds
  for the whole-seconds part; type 0x25 (`GetDelayFirmwareType`), 0, tenths for the
  remainder (milliseconds / 100, rounded down).

De-duplication of `H`: `CRecord::operator==` (`$1001D2C0`) compares two records with IR
codes by the code alone (`CBaseIR::operator==`: same non-empty bytes), so commands of
different types or toggle flags with the same code share one record. Records without codes
compare by type, then by the command's own `operator==`: the repeat and delay records
`BuildMacro` creates compare by their value, so equal ones are shared, and amp commands
compare by `AmpCmd`, every `<Parameter>` and a Go to Page's `<PageContext>`, so two amp
commands that send the same bytes get separate records if any of those differ. A capture
with Go to Page commands differing only in a later slot's parameter, or only in their page
context, showed one extra record each. **[inferred]** Fields beyond these (name, brand) are
not known to take part; no project has had amp commands that differ only there.

Go to Page (38) sends its first parameter, but the page it leads to, for the keypad, Tier2
and icon walks, is its `<PageContext RefID>` (`CDEPrjCommandAmpMrc88::GetPage`, set by its
`serialize` from that element). A capture confirmed both: parameters changed with the page
context kept left the page tables unchanged, and a page context changed with the parameters
kept changed them. A Go to Page without a `<PageContext>` is refused.

CmdHeader (`E`), from `CDEPrjFirmwareCmdHeaderMrc`: type field = `0x06`, `0x04`, `0x02`
or `0x40` for routing types 1, 2, 3 and 5 (else 0, as for type 4, IR emitters). Type 1 to the
command's own zone counts as 3. EventInputMapping 2 sets `0x08`, and conditions set `0x80`.
Then two bytes: type 1 is `output − 1, 0`, type 2 is `0, output − 1`, type 5 is
`RS232SystemPort, output`, others `0, 0`. The output is the first one listed, or 0 with none (`CBaseCmdRouting::GetOutput`).
An earlier version of this doc had type 1's bytes the other way round; a real unit's
project settled it.

Routing conditions: `<RoutingInfo>` may hold `<ConditionList>` with `<Condition Type Trigger
Value LogicalOperator>` (`CCmdCondition::serialize`; names from base.dll's `PRJ_CONDITION_*`,
except `Type`, which the capture confirmed). A non-empty list (`GetHasConditions`) sets `0x80`
and adds, after the two output bytes, the count and one byte per condition
(`GetConditionsData`, `$1000ED70`): `Value` in bits 0-3, `Type` 1 or 2 as `0x10` or `0x20`,
`Trigger` 1 as `0x40`, `LogicalOperator` 2 as `0x80`. An empty `<ConditionList/>` adds
nothing. **[inferred]** What a condition tests is not traced; `Value` fits a zone or source
number.

Toggles, repeats (on IR and on an amp command), delays of 2.5, 0.8 and 3 s, and routing
type 2 were checked with a harness capture of a test project: all 18 tables match. So were
amp commands 2, 5, 8, 11, 17, 0x21 and 0x22 with positive, negative, odd and per-slot values,
in a second test project, and routing conditions (one, two, all-zero and an empty list) in a
third.

Not ported yet, and refused by the builder: commands with more than two codes (`BuildMacro`
would send each with toggle flag 0; not confirmed), delays over 255 s (the seconds byte would
wrap), amp parameters that don't fit in a byte (Dragon truncates them), IR types other than
1 and 14, condition fields outside the values above (Dragon would drop or mask the bits),
and other children of `<RoutingInfo>`.

### Triggers, power management, explicit **[code, verified against Dragon's output]**

After the zones, `BuildSenseSetupTable` adds two `J` records (`CreatePowerManagementEntry`),
filled with the SenseSetup power-management macros 2 and 1, then one `K` record
(`BuildTriggerTable`), filled from SenseSetup trigger macros. `BuildExplicitTable` adds an `L`
record only when the RS-232 container has commands. Neither reference project has any of
these macros, so both give `K` = `01 00 00`, `J` = `01 00 02 00 00 00 00` and `L` = `01 00`. The
builder refuses projects with `<SenseSetup>` macros or `<Rs232List>` entries: filling these
tables calls `BuildMacro`, whose `D E H` records and their order are not confirmed here.

### Tier2 **[code, verified against Dragon's output]**

`CreateTier2Record` makes the table's only record, zeroed. Per zone (`BuildTier2Table`, only
zones 1-8 of a non-expanded system), for each source button of the zone's universal page
(`GetSourceGTLs`, by key), Dragon walks from the source: each button not yet seen for this
source is checked, then the walk follows its page link and the Go to Page target of its macro
1, then macro 2 (`GetCommandPage(gtl, 1)` and `(gtl, 2)`: `PUSH 1`/`PUSH 2` at `$100069DB`/
`$10006A68`). A page with `IncludeUniversal` visits the universal buttons first, then its own.
A button whose second `<Macro>` (`GetMacro(2)`; `GetMacro` is 1-based) has commands, and
whose key is at most 0x14, sets bit `key % 8` of byte `key / 8` in the entry at
`(zone − 1) × 24 + (source key − 3) × 3` (`$1002D480`, `$1002D5B0`).

Refused because the reference projects can't confirm them: universal buttons outside keys
3-10 (Dragon would index past the record) or without a page link, a macro with Go to Page to
more than one page (`GetCommandPage` takes the first of a set whose order is not traced), and
expanded systems. **[inferred]** `IsCmdListEmpty(true)` is read as "no commands".

### Source icons **[code, verified against Dragon's output]**

A source button on a page can show an icon: `<IconList><GTLView RefID>` names an icon button,
whose first `<Graphic>`'s `<ImageData>` is a 31 × 9 PNG (`GetFirstIcon`, `GetFirstGraphic`).

- **Icon set** (`:`): a page's icons, keyed by the showing button's key (`GetSourceIcons`), 8
  slots of 31 columns. `BuildTopData` packs rows 0-7 of a column into one byte (bit = row),
  `BuildBottomData` row 8 into bit 0 of another. A pixel is lit when red, green and blue are
  all 0 (`GetPixelColor`; alpha is not read). Each 256-byte half ends with
  `CXTCrc::Compute16` (= `xantech_crc16`) of its first 0xFE bytes, little-endian. Equal sets
  are shared. The first record is the global set, from the first keypad's universal page
  (`BuildGlobalIconSetRecord`).
- **Zone usage** (`;`, one record per zone): the global set, then the set of each page of
  `GetPageListFromKeypad` that has icons, the universal page excluded. A page's position is
  its index in this list; pages without icons are at 0.
- **Zone/source/page map** (`<`, `=`): per zone, per source button of the universal page by
  key, one `<` record of (position, page ID) for every page the button leads to
  (`GetPageListFromGTLView`), and one `=` record pointing at it.

Page lists come from `CDETxnManager::GetPageListFromPage`: the page, then recursively every
page its buttons link or jump to (`CDETxnManagerMrc88::GetPageListFromGTL`). Dragon keeps them
in a `std::set` of page pointers, so their order is the order the pages were allocated.
**[inferred]** That is the order the file first mentions each page: it reproduces the zone
usage order of the second sample (pages 80, 81, 82, 83, 74, 77), which neither page ID nor
library order does. Within a `<` record the entries sit in a map keyed by position or by page;
the samples cannot tell which, so the builder refuses a project where the two orders differ or
two pages share a position. Also refused: sets of fewer than 8 icons (what an empty slot
encodes is not confirmed), buttons with more than one icon, icons that are not 31 × 9 8-bit
RGB/RGBA PNGs, a first universal page without icons, and zones without a keypad.

### Options **[code, verified against Dragon's output]**

245 bytes, no header, zeroed first (`CDEPrjFirmwareOptionsMrc88` constructor), then filled by
`BuildFirmwareData`. Offsets come from the `CDEPrjFirmwareOptionsMrc88Base` accessors. Zones
are 1-8 (`GetRequiredZoneCount`; an expanded system's second unit maps to the same bytes).

| Offset | Content |
|---|---|
| 0x00 | bit 0 whole house (`MonitorLockoutSettings@WholeHouseEnabled`), 1 IR routing (`Options@IRRouting`), 2-3 expanded, 4 zone audio input (`ZoneAudioInput@PrimaryAudioEnabled`) |
| 0x02, 0x03 | 0xFF when `PriorityLockoutEnabled` (both read the same flag), else 0 |
| 0x04-0x0B | RC68 group code per zone: the zone's first keypad's `GroupCode` |
| 0x0C-0x2B, 0x2C-0x4B | zone links, dynamic then static: 2 bytes per zone (the second for zones 9-16), bit = linked zone − 1 |
| 0x4C-0x53 | monitor lockout per zone, bit = source − 1 |
| 0x54 | zone administrators, bit = zone − 1 |
| 0x55 | LCD backlight (`Options@Backlight`; 0xFFFF, always on, is sent as 0xFF) |
| 0x56-0x5D | debounce per control sense: `DebounceSetting` 1, 2, 4, 5 → 0x05, 0x10, 0x50, 0x7F, else 0x30 |
| 0x5E | video sense, bit = source − 1: sources whose trigger or power-management sense has macros |
| 0x5F-0x61, 0x71 | paging setup, control source, audio source, duration |
| 0x62-0x69 | paging action per zone |
| 0x6A | IR loopback (`Zone@IrLoopBackEnabled`), bit = zone − 1 |
| 0x6B-0x6F, 0x72-0x76 | primary, secondary port: baud, data bits, stop bits, parity, driver |
| 0x77-0xA0, 0xA1-0xCA | primary, secondary router: enabled, default port (0xFF for none), then 8 bytes each of baud, parity, data bits, stop bits, driver for router ports 1-8 |
| 0xCB, 0xCC | dual tuner output 1, 2 source − 1, or 0xFF |
| 0xCD-0xD4 | preamp volume type per zone (0, 1, 2; others 0) |
| 0xD5-0xDC | sub-zone keypads per zone, bit per keypad |
| 0xDD-0xE8 | music server outputs 0-3: source bit, zone audio inputs 1-8, 9-16 |
| 0xE9-0xF4 | iPorts 1-4, the same three bytes |

Port settings are the XML enum values as stored. The driver byte is `GetFirmwareDriverId`:
DriverType 0, 1, 2, 6 → 0, 1, 2, 3; type 7 depends on the device ID; anything else 0. Router
port `i` reads bank `i + 1`, i.e. `<RS232Settings Port="i+1">` (`PUSH EAX` after `ADD EAX,1` at
`$10016298`). The dual tuner counts as enabled when the primary, then the secondary, port
has DriverType 2 and DeviceID 0, or with its router on, one of its router ports does
(`GetDriverPort`, `GetDeviceSettings`). Dragon reads a port's router switch from the
port's `RouterDefaultPortEnabled` attribute, and "use a default port" from the
`<RS232Router>`'s attribute of the same name (`CDEPrjRs232PortSettings::serialize`).

Built in full: the flags, priority lockout, RC68 group codes, backlight, debounce, IR
loopback, ports and router port settings, router default ports, dual tuner, preamp and zone
links. Refused: monitor lockouts and administrators, paging, sub-zone keypads, music-server and
iPort connections, routers switched on (turning one on also resets the port's driver), DriverType 7,
non-zero DeviceIDs, zones without a keypad (Dragon then uses a default group code that is 0 in
the constructor but may be set elsewhere), and projects without zones 1-8. **[inferred]** The
XML attribute names above are matched to model fields by name; the samples confirm IRRouting,
WholeHouseEnabled, Backlight, GroupCode, DebounceSetting, the port and router-port settings,
DriverType and the dual tuner sources.

Zone links (`<ZoneLinking><Item Zone1 Zone2 LinkType>`, names from base.dll's
`PRJ_MRC_FIRSTZONE_ATTRIB` etc.) load into `CDEPrjZoneLinkMrc`, which keeps one type per pair
in either order: a later item replaces it, and type 0 removes it. `BuildZoneLinkingData`
(`$1000FF80`) asks for each pair a < b, and `LinkZones` sets the other zone's bit in both
zones' bytes: dynamic (type 1) at `0x0A + 2 × zone`, static (type 2) at `0x2A + 2 × zone`.
Verified against Dragon with a static 4-6, dynamic 1-2 and static 3-8 link. Per Dragon's guide,
linked zones share power and source but keep their own volume and mute.

## Reading from the unit **[code]** **[fw]**

All are read-only and implemented in `mrc88/host.py` (`python3 -m mrc88 whoami|checksums|backup`).
The unit's side mirrors `SendData`: it sends the reply id and the chunk type/length bytes and
the host echoes each one; the host answers each chunk with `0x06` (CRC good) or `0x03`
(resend, up to 3 times); the data ends with an `0xFF` the host echoes.

```
# Who am I (CDEXferMRC::GetVersionSequence; handler page 2 $F159)
Handshake; SendAndVerify('('); ReceiveSequence(0xA1); ReceiveData   # 104 bytes from $6674
ReceiveSequence(0xFF); SendAndVerify(0xFF); close

# Checksums (CDEXfer2MRC::GetTableCrcs; handler $F458)
Handshake; SendAndVerify('+'); ReceiveSequence(0xD1); ReceiveData   # 8 bytes
ReceiveSequence(0xFF); SendAndVerify(0xFF); close

# Project backup (CDEXferMRC88::GetProjectRecoveryBlockSize / GetPrjRecoveryDataBlock;
# handler $F6A3 loops over sub-commands until 0xFF, echoing each)
Handshake; Sequence('%'): SendAndVerify('s'); ReceiveSequence('|'); ReceiveData; EndSync
    -> u16 LE size of block 1, u16 LE size of block 2 (Dragon also reads a u32 third size;
       v2.27 sends only 4 bytes)
Handshake; Sequence('%'): SendAndVerify('q'); ReceiveSequence('z'); ReceiveData; EndSync
Handshake; Sequence('%'): SendAndVerify('r'); ReceiveSequence('{'); ReceiveData; EndSync  # if block 2
```

- **Who am I**: the 0x68 bytes at `$6674`. Bytes 0-1 are the unit type, a big-endian HC11
  word: v2.27 sets `0x0060` at reset (`$A8CE`) and `0x0070` when the board probes as an
  MRAUDIO8X8 (`$AD01`), and its banner (`$B84C`) prints "MRA88" for `0x0070`, "MRC88"
  otherwise. **[fw]** What an MRC88m reports is not known; `warm` refuses anything but
  `0x0060`/`0x0070`. (An earlier note here listed 9, 0x23, 0x24 and 0x25 as MRC88 types; those
  were exception-state counters in the decompile and `.ddp` `Project Type="9"`, not reply
  values.) Byte 2 is the firmware minor and byte 3 the major, both binary: v2.27 is `1B 02`
  (the reply template on page 3 at `$B5AA` starts `00 60 1B 02` **[fw]**, and a real v2.27
  unit reported it on first contact). The debug banner at `$B875` prints these bytes as hex
  nibbles, which once led this doc to read them as BCD. From byte 6 come two bytes per
  keypad (8 zones × 4), minor then major like the unit's own: `19 02` is v2.25 and `1C 02`
  v2.28. A keypad reports its version as two BCD bytes (`25 02`), which the device-report
  handler (page 0, `$C498`) converts to binary; devices of type 6 (SPLCD-style touchpanels)
  are stored as sent **[fw]**. Byte 70 is the keypad-bus HC05 version; its encoding is not
  traced (a real unit reports `0x19`). See [hardware.md](hardware.md#keypad-firmware).
- **Checksums**: two 4-byte results. The first (`$B5CA`) runs a checksum over the project
  table areas (`$662C`–`$665D` hold their offsets and lengths, see below); the second (`$B812`) over the
  stored backup. **Not per table**: a match says the 13 macro tables are identical, a
  mismatch does not say which table differs. The options and icon tables aren't covered: on a
  real unit, an upload that changed only Options byte `0x6F` left the project and `H` checksums
  the same **[unit]**.
- **Backup**: block 1 lives in flash banks 4-5 and block 2 in banks 6-7 (see below). Joined,
  they are a zip archive (Dragon's `COSZip`, Xceed Zip) holding the `.ddp`. A unit programmed
  by software that never sent `'&'` reports sizes 0 and has nothing to recover.

Checksum algorithm (traced; `mrc88/checksum.py`): the framing CRC (`$AFF9` → `$AFB6` →
`$AF75` is `xantech_crc16`), chained across tables in the order `M A B C`, then the running
value is complemented, then `J K L F G D E I`. Table `H` gets its own CRC (the
checksum routine can walk two banks, but `H` is only ever written to bank 2); so does each backup block. The reply is four big-endian u16s: project,
`H`, backup block 1, backup block 2.

### Where the tables are stored **[fw]**

The `'"'` handler (`$ECA3`) stores each table as received, through the chunk receiver
(page 0, `$E3E0`) and `$E9AD`, which writes in pieces of up to `$80` bytes to a numbered area.
The area's writer (page 2, jump table at `$B016`) selects a flash bank and writes into its
window, which runs from offset `$0100` to `$6000` (`$6522` = `$0100`, plus `$5F00`).

| Tables | Bank | Starts at | Room | Limit checked at |
|---|---|---|---|---|
| `A B E F G I J K L M`, back to back as they arrive | 0 | `$0180` (`$715C`) | `$5E80` (24,192 B) | `$B42B`: no write may start past the window |
| `C` | 3 | `$0100` | `$5F00` (24,320 B) | `$B42B` |
| `D` | 1 | `$0100` | `$5F00` (24,320 B) | `$B42B` |
| `H` | 2 | `$0100` | `$5B00` (23,296 B) | `$BD89`: offset + length ≤ `$5B00` |
| Backup block 1 (`$81`) | 4-5 | `$0100` | `$BE00` (48,640 B) | `$BEF7`: offset + length ≤ `$BE00` |
| Backup block 2 (`$82`) | 6-7 | `$0100` | `$BE00` (48,640 B) | `$BEF7` |

`$662C`–`$665D` hold each table's offset and length: `M` at `$662C`, then `A B C D E F G I J K L`
in four-byte steps from `$6630`, and `H`'s length at `$665C`. Apart from the transfer handler,
only the checksum routines (`$B5E9`, `$B99E`) read `C`'s and `D`'s entries; nothing walks a table
by record index.

A write the area refuses makes the chunk receiver answer `09` instead of ACK. `send_data` treats
that as a rejected chunk, retries, then raises `ProtocolError`. So a table or backup block that
is too big fails the transfer loudly; it is not written past its area. Chunks before the limit
have already been written by then. A write that starts inside the window but runs past its end
(at most `$80` bytes over) is split by `$B43E`; that path is not traced.

How much room the projects here use:

| Project | `C` | `D` | `H` | bank 0 |
|---|---|---|---|---|
| The unit's own | 17% | 11% | 6% | 6% |
| Xantech_MRC88 sample | 49% | 3% | 12% | 6% |
| MRC88Project sample | 19% | 1% | 1% | 5% |

The samples' backup zips are 28 KB and 54 KB: one block and two, out of 97,280 bytes.

## Project backup format **[code]**

`UTProjectRecovery::GetProjectRecoveryData` (utility.dll) saves the project with
`CDEPrjFile::Save(…, SUPPORTS_GFX_LIBRARY_PRJ_VERSION − 1, …)`, i.e. as file format 2, without
the preview image, and zips it with `COSZip::Compress`. Format 2 predates the shared graphics
library; base.dll's serializers differ below format 3 in three places:

- `CBasePrj::serialize` leaves out `<Library><Graphic>`.
- `CBaseGTLView::serialize` leaves out the graphics of a view with `Static="1"`.
- `CGraphic::serialize` writes each graphic in full as `<Graphic ID=…>` instead of a
  `<Graphic RefID>` reference.

The `DragonDropIR Version` attribute becomes 2. Dropping the images of static views is what
makes projects fit: the samples zip to about 620 KB as saved but 28 KB and 54 KB in format 2,
against 2 × 0xBE00 bytes of backup space. `mrc88/recovery.py` (`project_backup`) applies those
changes to the file's text, so the rest keeps the bytes MSXML wrote. **[inferred]** Whether
Dragon writes the file's own `DragonVersion` or its running version, and which name it gives
the file inside the zip, are not traced; Xceed's zip container also differs from Python's.
The unit stores the blocks as sent, so this does not affect it; Dragon's recovery takes the
file name from the archive and should read either, but that is untested.

`python3 -m mrc88 upload PROJECT.ddp` compiles the tables, builds this backup, sends both in
the sequence above, then checks the unit's `'+'` checksums against the ones computed for what
was sent.

Verification plan for a Mac-native builder: download the backup, compile its `.ddp`, compute
`expected_checksums()` and compare with the unit's `checksums` answer. First check on the
cable: `checksums --backup recovery.bin` must match the unit's backup CRCs, which proves the
algorithm and byte order on real hardware.
