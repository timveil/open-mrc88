"""Compile a Dragon project into MRC88 tables, following CDEPrjBuilderMrc88.

Covers zones, keypads, pages, GTLs, macros, commands, RC68 remotes and Tier2 (tables M A B C
D E H G F I), source icons (: ; < =), the system options (Options), and the empty triggers,
power management and explicit tables (K J L) of a project without SenseSetup macros or RS-232
strings. Traversal order matters: each table
lists records in the order they were first added, and references are byte offsets, so a
different order gives different bytes.
Project features the reference projects do not exercise raise BuildError rather than
being guessed at.
"""
from __future__ import annotations

from .ddp import Button, Command, Condition, Page, Project, Rs232Settings, Zone
from .icons import IconError, icon_set_data
from .records import (
    OPTIONS_BYTES, TIER2_BYTES, TIER2_SOURCES, TIER2_ZONES, CmdDataRecord, CmdHeaderRecord,
    GtlRecord, IconSetRecord, IconZoneUsageRecord, KeypadRecord, MacroRecord, OptionsRecord,
    PageRecord, PowerManagementRecord, Rc68Record, Rc68ZoneRecord, Tier2Record, TriggersRecord,
    ZoneRecord, ZoneSourcePageOffsetRecord, ZoneSourcePageRecord,
)
from .tables import Table, build_tables

COMMAND_IR = 1
COMMAND_DELAY = 3  # also the firmware type of a whole-seconds delay (GetDelayFirmwareType)
DELAY_TENTHS = 0x25  # firmware type of a delay's sub-second remainder, in tenths
COMMAND_REPEAT = 5
MAX_REPEAT = 30  # BuildMacro adds a CBaseCommandRepeat only for Repeat 1-30
COMMAND_AMP = 6
COMMAND_RS232 = 13
COMMAND_IR_LIBRARY = 14  # a code-library IR code (ACode, GroupCode, FunctionCode)
# CDEPrjTableCmdDataMrc::CRecord::BuildTable(CommandDataType) sends types 1, 0x0E, 0x13, 0x16,
# 0x1A-0x1C, 0x1F and 0x22 as an IR command (GetFirmwareCommandType maps 0x1A-0x1C to 1). Only
# these two are in a project checked against Dragon or a unit.
IR_COMMAND_TYPES = {COMMAND_IR, COMMAND_IR_LIBRARY}
AMP_GO_TO_PAGE = 38
# CDEPrjCommandAmpMrc::GetDeviceParameters ($1000BF70), by AmpCmd: Set Balance is sign and
# magnitude, Set Treble and Set Bass are steps of 2 from 7, and these are sent 1 lower
# (Select Source and two zone commands, by Dragon's name list Link and Unlink with Zone).
AMP_SET_BALANCE = 5
AMP_SET_TONE = {8, 11}  # Set Treble, Set Bass
AMP_ONE_BASED = {14, 0x21, 0x22}
BALANCE_NEGATIVE = 0x20
TONE_CENTRE = 7
SECOND_MACRO_KEY = 0x20  # BuildGTL: macro 2 of a button goes under key + 0x20

# CDEPrjFirmwareCmdHeaderMrc::GetTypeFieldOutput, by CmdRoutingOutputType.
ROUTING_TYPE_FIELD = {1: 0x06, 2: 0x04, 3: 0x02, 5: 0x40}
INPUT_MAPPING_FLAG = 0x08  # GetTypeField: EventInputMapping 2
CONDITIONS_FLAG = 0x80  # GetTypeField: GetHasConditions (a non-empty <ConditionList>)
# GetConditionsData ($1000ED70): one byte per condition, Value in bits 0-3 and these bits.
CONDITION_TYPE_BITS = {0: 0, 1: 0x10, 2: 0x20}
CONDITION_TRIGGER_BITS = {0: 0, 1: 0x40}
CONDITION_OPERATOR_BITS = {1: 0, 2: 0x80}
CONDITION_VALUE_MAX = 0x0F

# Tier2 ($1002D480/$1002D5B0): the entry is (zone key - 1, source key - 3), and only keys up
# to 0x14 fit the 3-byte bitmap. Dragon does not check the source key; out of range it would
# write past the record, so such projects are refused.
TIER2_FIRST_SOURCE_KEY = 3
TIER2_MAX_KEY = 0x14

# Options table byte offsets (CDEPrjFirmwareOptionsMrc88Base accessors).
OPT_FLAGS = 0x00  # bit 0 whole house, 1 IR routing, 2-3 expanded, 4 zone audio input
OPT_PRIORITY_LOCKOUT = 0x02  # and 0x03, the expanded copy
OPT_RC68_GROUP = 0x04  # + zone - 1
OPT_LCD_BACKLIGHT = 0x55
OPT_DEBOUNCE = 0x55  # + control sense key
OPT_IR_LOOPBACK = 0x6A  # bit zone - 1
# GetDynamicZoneLinkByte / GetStaticZoneLinkByte: zone a's byte is base + 2a (the next byte is
# for zones 9-16 of an expanded system), bit GetFirmwareZoneNumber(b) = b - 1.
OPT_DYNAMIC_LINKS = 0x0A
OPT_STATIC_LINKS = 0x2A
LINK_OFFSETS = {1: OPT_DYNAMIC_LINKS, 2: OPT_STATIC_LINKS}  # ZoneLinkType: 1 dynamic, 2 static
OPT_PORT = (0x6B, 0x72)  # baud, data bits, stop bits, parity, driver; primary, secondary
OPT_ROUTER = (0x77, 0xA1)  # enabled, default port, then 8 each of baud, parity, data, stop, driver
OPT_DUAL_TUNER = 0xCB  # output 1, output 2 source (0-based) or 0xFF
OPT_PREAMP = 0xCC  # + zone
OPTIONS_ZONES = 8  # GetRequiredZoneCount of an MRC88
CONTROL_SENSES = 8  # 0x56-0x5D, up to the video sense byte
# BuildControlDebounceSettings: DebounceSetting -> firmware value, anything else 0x30.
DEBOUNCE = {1: 0x05, 2: 0x10, 4: 0x50, 5: 0x7F}
DEFAULT_DEBOUNCE = 0x30
BACKLIGHT_ALWAYS_ON = 0xFFFF
DRIVER_DUAL_TUNER = 2
# GetFirmwareDriverId: DriverType -> firmware id, anything else 0. Type 7 depends on the
# device ID, whose XML mapping is not confirmed, so it is refused.
FIRMWARE_DRIVER = {0: 0, 1: 1, 2: 2, 6: 3}


class BuildError(Exception):
    """The project uses something this port does not reproduce yet."""


class ProjectBuilder:
    def __init__(self, project: Project) -> None:
        self.project = project
        self.tables = {
            index: Table(index)
            for index in range(0x12)
        }

    def build(self) -> dict[str, bytes]:
        if self.project.expanded:
            raise BuildError("expanded systems (two linked controllers) are not ported yet")
        tier2 = bytearray(TIER2_BYTES)
        for zone in self.project.zones:
            keypad = self._keypad(zone) if zone.keypad else None
            self.tables[0x0F].add(ZoneRecord(keypad), dedupe=False)
            self.tables[0x07].add(Rc68ZoneRecord(self._rc68(zone)), dedupe=False)
            if zone.keypad:
                Tier2Walk(self, zone, tier2).run()
        self._sense_setup()
        self._icons()
        if self.project.rs232_entries:
            raise BuildError("incoming RS-232 strings (<Rs232List>, table 'L') are not ported yet")
        # Dragon creates the Tier2 record first (CreateTier2Record) and fills it in place; the
        # table is headerless and holds only this record, so adding it last gives the same bytes.
        self.tables[0x10].add(Tier2Record(bytes(tier2)), dedupe=False)
        self.tables[0x11].add(OptionsRecord(_options(self.project)), dedupe=False)
        return build_tables(self.tables.values())

    def _sense_setup(self) -> None:
        """BuildSenseSetupTable: power management ('J', two records from
        CreatePowerManagementEntry), then triggers ('K', always one record). Both only gain
        macros from <SenseSetup>, which no reference project has."""
        if self.project.sense_macros:
            raise BuildError("<SenseSetup> trigger and power-management macros are not ported yet")
        for _ in range(2):
            self.tables[0x04].add(PowerManagementRecord(None), dedupe=False)
        self.tables[0x03].add(TriggersRecord(), dedupe=False)

    # --- source icons (BuildIconSetTable, BuildIconZoneUsageTable, BuildIconZone*) ---------

    def _icons(self) -> None:
        """BuildGlobalIconSetRecord (the first keypad's universal page), then per zone the
        icon sets of its pages (';') and, per source button, the pages it leads to ('<', '=')."""
        keypads = [zone for zone in self.project.zones if zone.keypad]
        if len(keypads) != len(self.project.zones):
            raise BuildError("zones without a keypad: their icon tables are not confirmed")
        if not keypads:
            return
        first = keypads[0].keypad
        assert first is not None and first.universal_page is not None
        global_set = self._icon_set(self._page(first.universal_page))
        if global_set is None:
            raise BuildError("the first keypad's universal page has no source icons; not confirmed")
        for zone in keypads:
            assert zone.keypad is not None and zone.keypad.universal_page is not None
            universal = self._page(zone.keypad.universal_page)
            # GetPageListFromKeypad, without the universal page itself; an icon set's index in
            # the zone's list is its position, 0 being the global set.
            icon_sets = [global_set]
            positions: dict[int, int] = {}
            for page_id in self._reachable_pages([universal.id]):
                icon_set = self._icon_set(self._page(page_id)) if page_id != universal.id else None
                if icon_set is not None:
                    icon_sets.append(icon_set)
                    positions[page_id] = len(icon_sets) - 1
            if len(icon_sets) > 0xFF:
                raise BuildError(f"zone {zone.key}: {len(icon_sets)} icon sets")
            self.tables[0x0B].add(IconZoneUsageRecord(tuple(icon_sets)), dedupe=False)
            for source in sorted(self._buttons(universal), key=lambda button: button.key):
                entries = self._source_icon_pages(zone, source, positions)
                record = self.tables[0x0C].add(ZoneSourcePageRecord(entries), dedupe=False)
                self.tables[0x0D].add(ZoneSourcePageOffsetRecord(record), dedupe=False)

    def _source_icon_pages(self, zone: Zone, source: Button, positions: dict[int, int]) -> tuple[tuple[int, int], ...]:
        """BuildIconZoneSourcePageMapTable: (position, page ID) for each page the source
        button leads to (GetPageListFromGTLView). The entries sit in a map whose key is not
        known, position or page; both give the same order in the reference projects, so a
        project where they differ, or where two pages share a position, is refused."""
        if source.page_link is None:
            raise BuildError(f"zone {zone.key}: universal button {source.id} links to no page")
        pages = self._reachable_pages(_button_pages(source))
        entries = sorted((positions.get(page_id, 0), page_id) for page_id in pages)
        if len({position for position, _ in entries}) != len(entries):
            raise BuildError(f"zone {zone.key}, button {source.id}: two pages share an icon set position")
        if [page_id for _, page_id in entries] != sorted(pages):
            raise BuildError(f"zone {zone.key}, button {source.id}: page order of its icon map is not confirmed")
        for _, page_id in entries:
            if page_id > 0xFF:
                raise BuildError(f"page ID {page_id} does not fit the icon map")
        return tuple(entries)

    def _reachable_pages(self, start: list[int]) -> list[int]:
        """CDETxnManager::GetPageListFromPage, recursively: the pages, then every page their
        buttons lead to. Dragon keeps them in a set of page pointers, so in creation order."""
        found: set[int] = set()
        pending = list(start)
        while pending:
            page_id = pending.pop()
            if page_id in found:
                continue
            found.add(page_id)
            for button_id in self._page(page_id).button_ids:
                pending.extend(_button_pages(self.project.buttons[button_id]))
        order = {page_id: index for index, page_id in enumerate(self.project.page_order)}
        missing = found - set(order)
        if missing:
            raise BuildError(f"pages {sorted(missing)} are never defined or referenced")
        return sorted(found, key=order.__getitem__)

    def _icon_set(self, page: Page) -> IconSetRecord | None:
        """BuildIconSetRecord: GetSourceIcons keyed by button key, each icon button's first
        graphic as the image; equal sets are shared."""
        icons: dict[int, int] = {}
        for button in self._buttons(page):
            if len(button.icons) > 1:
                raise BuildError(f"button {button.id} has {len(button.icons)} icons; only the first is used")
            if button.icons:
                icons[button.key] = button.icons[0]
        if not icons:
            return None
        images = []
        for key in sorted(icons):
            icon = self.project.buttons.get(icons[key])
            if icon is None or not (icon.graphic_ids or icon.inline_image):
                raise BuildError(f"page {page.id}: icon {icons[key]} has no graphic")
            images_by_id = self.project.images or {}
            image = images_by_id.get(icon.graphic_ids[0]) if icon.graphic_ids else icon.inline_image
            if not image:
                raise BuildError(f"page {page.id}: icon {icons[key]} has no image data")
            images.append(image)
        try:
            top, bottom = icon_set_data(images)
        except IconError as exc:
            raise BuildError(f"page {page.id}: {exc}") from exc
        return self.tables[0x0A].add(IconSetRecord(top, bottom))

    # --- keypads, pages, GTLs (BuildKeypadTable / BuildPageTable / BuildGTLTable) ---------

    def _page(self, page_id: int) -> Page:
        try:
            return self.project.pages[page_id]
        except KeyError:
            raise BuildError(f"page {page_id} is referenced but not in the project") from None

    def _buttons(self, page: Page) -> list[Button]:
        """CBasePage::GetGTLViewList: the page's buttons in the order the project lists them
        (in both reference projects that is also ascending button ID)."""
        buttons = [self.project.buttons[button_id] for button_id in page.button_ids]
        keys = [button.key for button in buttons]
        if len(set(keys)) != len(keys):
            raise BuildError(f"page {page.id} has two buttons with the same key")
        return buttons

    def _keypad(self, zone: Zone) -> KeypadRecord:
        assert zone.keypad is not None
        if zone.keypad.universal_page is None:
            raise BuildError(f"zone {zone.key}'s keypad has no universal page")
        universal = self._page(zone.keypad.universal_page)
        # GetSourceGTLs returns the universal page's buttons in a map keyed by button key.
        universal_buttons = sorted(self._buttons(universal), key=lambda button: button.key)
        entries: dict[int, GtlRecord] = {}
        # CDETxnManager::GetSourceGTLs: the universal page's source buttons, by key; each
        # contributes the pages its macros jump to, then the page it navigates to.
        for source in universal_buttons:
            if source.page_link is None:
                continue
            for page_id in _source_pages(source):
                if page_id in entries:
                    raise BuildError(f"zone {zone.key}: page {page_id} is reached from two sources")
                entries[page_id] = self._gtl(self._page(page_id), universal_buttons, zone)
        page = self.tables[0x09].add(PageRecord(tuple(sorted(entries.items()))), dedupe=False)
        return self.tables[0x0E].add(KeypadRecord((page,)), dedupe=False)

    def _gtl(self, page: Page, universal_buttons: list[Button], zone: Zone) -> GtlRecord:
        entries: dict[int, MacroRecord] = {}
        buttons = (universal_buttons if page.include_universal else []) + self._buttons(page)
        for button in buttons:
            for index, commands in enumerate(button.macros[:2]):
                macro = self._macro(commands, zone)
                if macro is None:
                    continue
                key = button.key + SECOND_MACRO_KEY * index
                if key in entries:
                    raise BuildError(f"page {page.id}: key {key} is on the page and the universal page")
                entries[key] = macro
        return self.tables[0x08].add(GtlRecord(tuple(sorted(entries.items()))), dedupe=False)

    # --- RC68 (BuildRc68Zone) ----------------------------------------------------------------

    def _rc68(self, zone: Zone) -> Rc68Record | None:
        entries = []
        for code, commands in zone.rc68:
            macro = self._macro(commands, zone)
            if macro is not None:
                entries.append((code, macro))
        if not entries:
            return None
        return self.tables[0x06].add(Rc68Record(tuple(entries)), dedupe=False)

    # --- macros and commands (CDEPrjBuilderMrc::BuildMacro / BuildCmdHeader / BuildCommand) -

    def _macro(self, commands: tuple[Command, ...], zone: Zone) -> MacroRecord | None:
        if not commands:
            return None
        entries = []
        for command in commands:
            header = self.tables[0x00].add(CmdHeaderRecord(_routing_bytes(command, zone)))
            if command.type == COMMAND_DELAY:
                for part in _delay_bytes(command):
                    entries.append((header, self.tables[0x01].add(CmdDataRecord(part))))
                continue
            if not command.irs:
                # Repeat applies only to commands with IR codes; BuildMacro ignores it here.
                data = CmdDataRecord(_command_bytes(command), identity=_command_identity(command))
                entries.append((header, self.tables[0x01].add(data)))
                continue
            # A command with IR codes gives one record per code ($1000AC70), each after a
            # CBaseCommandRepeat when Repeat is 1-30. Two codes are a toggle.
            if len(command.irs) > 2:
                raise BuildError(f"{command.name!r}: {len(command.irs)} IR codes; only toggles (2) are confirmed")
            for ir in command.irs:
                if 0 < command.repeat <= MAX_REPEAT:
                    repeat = bytes((COMMAND_REPEAT, 0, command.repeat))
                    entries.append((header, self.tables[0x01].add(CmdDataRecord(repeat))))
                data = self.tables[0x01].add(CmdDataRecord(_ir_command_bytes(command, ir), ir))
                entries.append((header, data))
        if len(entries) > 0xFF:
            raise BuildError(f"macro with {len(entries)} commands")
        return self.tables[0x02].add(MacroRecord(tuple(entries)))


class Tier2Walk:
    """CDEPrjBuilderMrc88::BuildTier2Table for one zone. From each source button of the zone's
    universal page, follow buttons to pages (link, then the Go to Page targets of macros 1 and
    2, as GetCommandPage(gtl, 1) and (gtl, 2)); every button reached whose second macro is not
    empty sets its key's bit in the (zone, source) bitmap."""

    def __init__(self, builder: ProjectBuilder, zone: Zone, bitmaps: bytearray) -> None:
        assert zone.keypad is not None and zone.keypad.universal_page is not None
        if not 1 <= zone.key <= TIER2_ZONES:
            raise BuildError(f"zone {zone.key}: Tier2 has room for zones 1-{TIER2_ZONES}")
        self.project = builder.project
        self.builder = builder
        self.zone = zone
        self.bitmaps = bitmaps
        universal = builder._page(zone.keypad.universal_page)
        # GetSourceGTLs: the universal page's buttons, keyed (so ordered) by button key.
        self.sources = sorted(builder._buttons(universal), key=lambda button: button.key)
        for source in self.sources:
            if not 0 <= source.key - TIER2_FIRST_SOURCE_KEY < TIER2_SOURCES:
                raise BuildError(f"zone {zone.key}: universal button key {source.key} has no Tier2 entry")
            if source.page_link is None:
                raise BuildError(f"zone {zone.key}: universal button {source.id} links to no page")
        self.processed: dict[int, int] = {}  # button id -> source id (HasGTLViewBeenProcessed)

    def run(self) -> None:
        for source in self.sources:
            self._button(source, source)

    def _button(self, source: Button, button: Button) -> None:
        if self.processed.get(button.id) == source.id:
            return
        self.processed[button.id] = source.id
        if len(button.macros) > 1 and button.macros[1] and button.key <= TIER2_MAX_KEY:
            entry = ((self.zone.key - 1) * TIER2_SOURCES + source.key - TIER2_FIRST_SOURCE_KEY) * 3
            self.bitmaps[entry + button.key // 8] |= 1 << (button.key % 8)
        self._page(source, button.page_link)
        self._page(source, _command_page(button, 1))
        self._page(source, _command_page(button, 2))

    def _page(self, source: Button, page_id: int | None) -> None:
        if page_id is None:
            return
        page = self.builder._page(page_id)
        if page.include_universal:
            for button in self.sources:
                self._button(source, button)
        for button_id in page.button_ids:
            self._button(source, self.project.buttons[button_id])


def _options(project: Project) -> bytes:
    """CDEPrjFirmwareOptionsMrc88::BuildFirmwareData for a single (non-expanded) controller.
    Monitor lockout, paging, sub-zones, music server, iPort and video sense are
    only written as their empty state; projects that set them are refused."""
    options = project.options
    if options is None:
        raise BuildError("project has no <Options>")
    unported = {
        "monitor lockout or zone administrators": options.monitor_lockouts,
        "paging": options.paging,
        "music server inputs": options.music_server_connected,
        "iPorts": options.iports_enabled,
    }
    for feature, used in unported.items():
        if used:
            raise BuildError(f"Options: {feature}: not ported yet")
    zones = {zone.key: zone for zone in project.zones}
    if sorted(zones) != list(range(1, OPTIONS_ZONES + 1)):
        raise BuildError(f"Options: expected zones 1-{OPTIONS_ZONES}, found {sorted(zones)}")

    data = bytearray(OPTIONS_BYTES)
    _zone_links(data, options.zone_links)
    data[OPT_FLAGS] = options.whole_house | options.ir_routing << 1 | options.primary_audio_input << 4
    lockout = 0xFF if options.priority_lockout else 0
    data[OPT_PRIORITY_LOCKOUT] = data[OPT_PRIORITY_LOCKOUT + 1] = lockout
    for key, zone in zones.items():
        if zone.keypad is None:
            raise BuildError(f"zone {key} has no keypad; the default RC68 group code is not ported yet")
        if zone.subzone_keypads:
            raise BuildError(f"zone {key}: sub-zone keypads are not ported yet")
        data[OPT_RC68_GROUP + key - 1] = _byte(zone.keypad.group_code, "RC68 group code")
        data[OPT_IR_LOOPBACK] |= zone.ir_loopback << (key - 1)
        # BuildZonePreampSettings writes 0, 1 or 2 and leaves other volume types at 0.
        data[OPT_PREAMP + key] = zone.preamp_volume if zone.preamp_volume in (0, 1, 2) else 0
    if options.backlight == BACKLIGHT_ALWAYS_ON:
        data[OPT_LCD_BACKLIGHT] = 0xFF
    else:
        data[OPT_LCD_BACKLIGHT] = _byte(options.backlight, "Backlight")
    debounce = project.sense_debounce or {}
    for key in range(1, CONTROL_SENSES + 1):
        data[OPT_DEBOUNCE + key] = DEBOUNCE.get(debounce.get(key, 3), DEFAULT_DEBOUNCE)
    # The video sense byte stays 0: it marks sources whose trigger or power-management sense
    # has macros, and SenseSetup macros are refused.

    ports = options.rs232_ports
    for index, port in enumerate(ports):
        if port is None:
            raise BuildError(f"Options: RS-232 port {index + 1} has no <RS232Settings>")
        if port.router_enabled:
            raise BuildError(f"Options: RS-232 port {index + 1} router is not ported yet")
        _port_bytes(data, OPT_PORT[index], port.settings, (0, 1, 2, 3, 4))
        base = OPT_ROUTER[index]
        default = port.router_default_port
        data[base + 1] = 0xFF if default is None else _byte(default, "RouterDefaultPort")
        for router_port, settings in port.router.items():
            if not 1 <= router_port <= 8:
                raise BuildError(f"Options: router port {router_port}; expected 1-8")
            # Router blocks run baud, parity, data bits, stop bits, driver.
            _port_bytes(data, base + 2 + router_port - 1, settings, (0, 16, 24, 8, 32))

    # IsDualTunerEnabled: the first port (no router) whose driver is the dual tuner, device 0.
    tuner = [0xFF, 0xFF]
    if any(p.settings.driver_type == DRIVER_DUAL_TUNER for p in ports if p is not None):
        if options.dual_tuner is None:
            raise BuildError("Options: dual tuner driver without a <DualTuner> element")
        for index, source in enumerate(options.dual_tuner):
            if 1 <= source <= 8:
                tuner[index] = source - 1
    data[OPT_DUAL_TUNER:OPT_DUAL_TUNER + 2] = bytes(tuner)
    return bytes(data)


def _port_bytes(data: bytearray, base: int, settings: Rs232Settings, steps: tuple[int, ...]) -> None:
    """Write baud, data bits, stop bits, parity and driver at base + the matching step."""
    if settings.device_id:
        raise BuildError(f"Options: RS-232 DeviceID {settings.device_id} is not ported yet")
    if settings.driver_type == 7:
        raise BuildError("Options: RS-232 driver type 7 is not ported yet")
    driver = FIRMWARE_DRIVER.get(settings.driver_type, 0)
    baud, data_bits, stop, parity, drv = steps
    data[base + baud] = _byte(settings.baud_rate, "BaudRate")
    data[base + data_bits] = _byte(settings.data_bits, "DataBits")
    data[base + stop] = _byte(settings.stop_bits, "StopBits")
    data[base + parity] = _byte(settings.parity, "Parity")
    data[base + drv] = driver


def _byte(value: int, name: str) -> int:
    if not 0 <= value <= 0xFF:
        raise BuildError(f"Options: {name} {value} does not fit in a byte")
    return value


def _zone_links(data: bytearray, items: tuple[tuple[int, int, int], ...]) -> None:
    """BuildZoneLinkingData ($1000FF80) and CDEPrjFirmwareOptionsMrc88Base::LinkZones: each
    linked pair sets the other zone's bit in both zones' bytes. CDEPrjZoneLinkMrc keeps one
    type per pair (in either order); a later <Item> replaces it, and type 0 unlinks."""
    links: dict[tuple[int, int], int] = {}
    for first, second, kind in items:
        if not (1 <= first <= OPTIONS_ZONES and 1 <= second <= OPTIONS_ZONES) or first == second:
            raise BuildError(f"Options: zone link {first}-{second}: expected two zones of 1-{OPTIONS_ZONES}")
        if kind not in (0, *LINK_OFFSETS):
            raise BuildError(f"Options: zone link {first}-{second}: LinkType {kind}")
        pair = (min(first, second), max(first, second))
        if kind:
            links[pair] = kind
        else:
            links.pop(pair, None)
    for (first, second), kind in links.items():
        base = LINK_OFFSETS[kind]
        data[base + 2 * first] |= 1 << (second - 1)
        data[base + 2 * second] |= 1 << (first - 1)


def _command_page(button: Button, macro: int) -> int | None:
    """CDETxnManagerMrc88::GetCommandPage: the page a macro's Go to Page commands lead to. It
    takes the first of a collected set whose order is not known, so more than one is refused."""
    if len(button.macros) < macro:
        return None
    pages = set(_go_to_pages(button.macros[macro - 1]))
    if len(pages) > 1:
        raise BuildError(f"button {button.id}, macro {macro}: Go to Page to more than one page {sorted(pages)}")
    return pages.pop() if pages else None


def _source_pages(source: Button) -> list[int]:
    pages = [page for macro in source.macros for page in _go_to_pages(macro)]
    assert source.page_link is not None
    pages.append(source.page_link)
    return list(dict.fromkeys(pages))


def _button_pages(button: Button) -> list[int]:
    """CDETxnManagerMrc88::GetPageListFromGTL: the button's link and its Go to Page targets."""
    pages = [page for macro in button.macros for page in _go_to_pages(macro)]
    if button.page_link is not None:
        pages.append(button.page_link)
    return pages


def _go_to_pages(commands: tuple[Command, ...]) -> list[int]:
    """The pages a macro's Go to Page commands lead to: each command's <PageContext>
    (CDEPrjCommandAmpMrc88::GetPage), not its parameters, which only give the byte sent. A
    capture with parameters and page contexts that differ confirmed it. Without a page
    context GetPage is null, which is not traced, so it is refused."""
    pages = []
    for command in commands:
        if command.type != COMMAND_AMP or command.amp_command != AMP_GO_TO_PAGE:
            continue
        if command.page is None:
            raise BuildError(f"{command.name!r}: Go to Page without a <PageContext>")
        pages.append(command.page)
    return pages


def _routing_bytes(command: Command, zone: Zone) -> bytes:
    """CDEPrjFirmwareCmdHeaderMrc: type field, then two output bytes, then with conditions
    their count and one byte each."""
    routing = command.routing
    if routing is None:
        raise BuildError(f"{command.name!r} has no <RoutingInfo>")
    if routing.other_children:
        raise BuildError(f"{command.name!r}: <RoutingInfo> has elements that are not ported yet")
    kind = routing.type
    # CBaseCmdRouting::GetOutput() is the first output, or 0 with none. Types 1 and 2 send
    # output - 1, so they need one; RS-232 (5) without one sends 0.
    if len(routing.outputs) > 1 or (kind in (1, 2) and not routing.outputs):
        raise BuildError(f"{command.name!r}: routing type {kind} with outputs {routing.outputs}")
    output = routing.outputs[0] if routing.outputs else 0
    if kind == 1 and output == zone.key:  # GetRoutingType: own zone counts as "this zone"
        kind = 3
    field = ROUTING_TYPE_FIELD.get(kind, 0)
    if routing.input_mapping == 2:
        field |= INPUT_MAPPING_FLAG
    if routing.conditions:
        field |= CONDITIONS_FLAG
    first = second = 0
    if kind == 1:  # Dragon's output for a real unit's project: 06, output - 1, 00
        first = output - 1
    elif kind == 2:  # Dragon's output for a test project: 04, 00, output - 1
        second = output - 1
    elif kind == 5:
        first, second = routing.rs232_port, output
    if not routing.conditions:
        return bytes((field, first, second))
    if len(routing.conditions) > 0xFF:
        raise BuildError(f"{command.name!r}: {len(routing.conditions)} routing conditions")
    return bytes((field, first, second, len(routing.conditions), *map(_condition_byte, routing.conditions)))


def _condition_byte(condition: Condition) -> int:
    """GetConditionsData: Dragon sends values outside these sets as 0 bits, or masks Value to 4
    bits; such conditions are refused."""
    if (
        condition.type not in CONDITION_TYPE_BITS
        or condition.trigger not in CONDITION_TRIGGER_BITS
        or condition.logical_operator not in CONDITION_OPERATOR_BITS
        or not 0 <= condition.value <= CONDITION_VALUE_MAX
    ):
        raise BuildError(f"routing condition {condition} is out of range")
    return (
        condition.value
        | CONDITION_TYPE_BITS[condition.type]
        | CONDITION_TRIGGER_BITS[condition.trigger]
        | CONDITION_OPERATOR_BITS[condition.logical_operator]
    )


def _command_bytes(command: Command) -> bytes:
    """CDEPrjTableCmdDataMrc::CRecord::BuildTable for a command without IR codes."""
    if command.type == COMMAND_AMP:
        return bytes((COMMAND_AMP, command.amp_command or 0, *_amp_parameters(command)))
    if command.type in IR_COMMAND_TYPES or command.type == COMMAND_RS232:
        raise BuildError(f"{command.name!r}: command type {command.type} without IR data")
    raise BuildError(f"{command.name!r}: command type {command.type} is not ported yet")


def _command_identity(command: Command) -> tuple[object, ...] | None:
    """What Dragon's CmdData operator== compares for a command without codes. Amp commands
    with the same bytes but different parameters (any keypad slot) or a different Go to Page
    <PageContext> are kept apart, as a capture showed; other commands compare by bytes."""
    if command.type != COMMAND_AMP:
        return None
    return ("amp", command.amp_command, command.parameters, command.page)


def _delay_bytes(command: Command) -> list[bytes]:
    """BuildMacro splits a delay into whole seconds and the remainder, each its own
    CBaseCommandDelay; BuildTable ($1001D460) writes 0, then seconds, or tenths for the
    remainder (firmware type 0x25, GetDelayFirmwareType). Zero parts are left out."""
    seconds, remainder = divmod(command.delay_ms, 1000)
    if seconds > 0xFF:
        raise BuildError(f"{command.name!r}: delay of {command.delay_ms} ms does not fit in a byte")
    parts = []
    if seconds:
        parts.append(bytes((COMMAND_DELAY, 0, seconds)))
    if remainder:
        parts.append(bytes((DELAY_TENTHS, 0, remainder // 100)))
    return parts


def _ir_command_bytes(command: Command, ir: bytes) -> bytes:
    """BuildTable for one IR code of a command: RS-232 ($1001D4B0) is the length, then the
    string; IR ($1001D3F0) is IsToggle (two codes), then the code as stored in the file."""
    if command.type == COMMAND_RS232:
        if len(ir) > 0xFF:
            raise BuildError(f"{command.name!r}: RS-232 string of {len(ir)} bytes")
        return bytes((COMMAND_RS232, len(ir))) + ir
    if command.type in IR_COMMAND_TYPES:
        return bytes((command.type, len(command.irs) == 2)) + ir
    raise BuildError(f"{command.name!r}: command type {command.type} is not ported yet")


def _amp_parameters(command: Command) -> tuple[int, ...]:
    """CDEPrjCommandAmpMrc::GetDeviceParameters ($1000BF70): nothing without parameters, else
    one byte from the first (GetFirstParameter). Dragon truncates to a byte; values that
    would wrap are refused."""
    if not command.parameters:
        return ()
    amp = command.amp_command
    value = command.parameters[0]
    if amp == AMP_SET_BALANCE and value < 0:
        value = -value | BALANCE_NEGATIVE
    elif amp in AMP_SET_TONE:
        value = (value - (value & 1)) // 2 + TONE_CENTRE  # odd values step down first
    elif amp in AMP_ONE_BASED:
        value -= 1
    if not 0 <= value <= 0xFF:
        raise BuildError(f"{command.name!r}: amp command {amp} parameter {command.parameters[0]} does not fit")
    return (value,)


def build_project(project: Project) -> dict[str, bytes]:
    return ProjectBuilder(project).build()
