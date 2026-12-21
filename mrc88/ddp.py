"""Read Universal Dragon project files (.ddp): XML, <DragonDropIR Version="4">."""
from __future__ import annotations

import base64
import binascii
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path


class DdpError(Exception):
    """The file is not a Dragon project this code understands."""


@dataclass(frozen=True)
class Condition:
    """<ConditionList><Condition>: CCmdCondition, a test the MRC88 makes before sending."""

    type: int  # +0x34
    trigger: int  # +0x38
    value: int  # +0x40
    logical_operator: int  # +0x3c


@dataclass(frozen=True)
class Routing:
    """<RoutingInfo>: where the MRC88 sends a command."""

    type: int  # CmdRoutingOutputType: 1, 2 zone outputs; 3 this zone; 5 RS-232; 0 none
    outputs: tuple[int, ...]
    rs232_port: int
    input_mapping: int  # EventInputMapping
    conditions: tuple[Condition, ...] = ()
    other_children: bool = False  # children besides <OutputList> and <ConditionList>


@dataclass(frozen=True)
class Command:
    name: str
    brand: str
    component: str
    type: int
    amp_command: int | None
    ir_bytes: int
    routing: Routing | None = None
    parameters: tuple[int, ...] = ()
    irs: tuple[bytes, ...] = ()  # each <IR><Data>: an IR code or an RS-232 string
    repeat: int = 0  # Repeat attribute (CBaseCommand +0xb8)
    delay_ms: int = 0  # DelayLength of a delay command (CBaseCommandDelay +0xdc)
    page: int | None = None  # <PageContext RefID> of a Go to Page (CDEPrjCommandAmpMrc88::GetPage)


@dataclass(frozen=True)
class Button:
    id: int
    name: str
    commands: tuple[Command, ...]
    goes_to_pages: tuple[int, ...]
    key: int = 0
    macros: tuple[tuple[Command, ...], ...] = ()  # GTL macro 1 (press), 2, ...
    page_link: int | None = None  # GTL/Item/PageContext: page this button navigates to
    icons: tuple[int, ...] = ()  # <IconList><GTLView RefID>: the source icon buttons it shows
    graphic_ids: tuple[int, ...] = ()  # <Graphic RefID>, in order
    # Format 2 (the unit's backup copy) writes graphics inline instead of in the library:
    # the first <Graphic>'s <ImageData>, when it is inline.
    inline_image: bytes | None = None


@dataclass(frozen=True)
class Page:
    id: int
    name: str
    button_ids: tuple[int, ...]
    key: int = 0
    include_universal: bool = False


@dataclass(frozen=True)
class Keypad:
    address: int
    backlight: int
    group_code: int
    universal_page: int | None


@dataclass(frozen=True)
class Zone:
    key: int
    name: str
    keypad: Keypad | None
    rc68_macros: int
    rc68: tuple[tuple[int, tuple[Command, ...]], ...] = ()  # (RC68 command code, macro)
    ir_loopback: bool = False
    preamp_volume: int = 0  # PreampVolumeType
    subzone_keypads: int = 0  # <SubZoneKeypad> entries with a non-zero Value


@dataclass(frozen=True)
class Rs232Settings:
    """<RS232Settings>: enum values as Dragon stores them (BaudRate 5 is 9600)."""

    baud_rate: int
    data_bits: int
    stop_bits: int
    parity: int
    driver_type: int
    device_id: int


@dataclass(frozen=True)
class Rs232Port:
    """<PrimaryRs232Port> or <SecondaryRs232Port>."""

    settings: Rs232Settings
    # CDEPrjRs232PortSettings::serialize reads the router switch from the port's
    # RouterDefaultPortEnabled attribute, and "use a default port" from the <RS232Router>'s.
    router_enabled: bool
    router_default_port: int | None
    router: dict[int, Rs232Settings]  # by Port, 1-8


@dataclass(frozen=True)
class Options:
    """<Options>: system settings, compiled into the Options table."""

    ir_routing: bool
    backlight: int
    whole_house: bool
    priority_lockout: bool
    monitor_lockouts: int  # children of <SourceMonitorLockout> and <ZoneAdministrator>
    zone_links: tuple[tuple[int, int, int], ...]  # <ZoneLinking><Item Zone1 Zone2 LinkType>
    dual_tuner: tuple[int, int] | None  # <DualTuner> Output1Source, Output2Source
    primary_audio_input: bool
    paging: bool  # <PagingOptions Enabled>
    rs232_ports: tuple[Rs232Port | None, Rs232Port | None]  # primary, secondary
    music_server_connected: bool  # any <MusicServer/Output> with a source or zone input
    iports_enabled: int


@dataclass(frozen=True)
class Project:
    dragon_version: str
    project_type: int
    zones: tuple[Zone, ...]
    pages: dict[int, Page]
    buttons: dict[int, Button]
    graphics: int
    expanded: bool = False  # <Options Expanded>: a linked second controller
    sense_macros: int = 0  # <Macro>/<Command> under <SenseSetup>: trigger or power macros
    rs232_entries: int = 0  # children of <Rs232List>: incoming RS-232 strings
    options: Options | None = None
    sense_debounce: dict[int, int] | None = None  # control sense key -> DebounceSetting
    # Page IDs in the order the file first mentions them. Dragon creates a page object at its
    # first reference, and sets of pages are ordered by object address ([inferred]).
    page_order: tuple[int, ...] = ()
    images: dict[int, bytes] | None = None  # graphic ID -> <ImageData>, for icon graphics only


def _int(element: ET.Element, name: str, default: int | None = None) -> int:
    value = element.get(name)
    if value is None or value == "":
        if default is None:
            raise DdpError(f"<{element.tag}> has no {name} attribute")
        return default
    try:
        return int(value)
    except ValueError:
        raise DdpError(f"<{element.tag} {name}={value!r}> is not a number") from None


def _ref(element: ET.Element | None) -> int | None:
    return None if element is None else _int(element, "RefID")


def _routing(element: ET.Element | None) -> Routing | None:
    if element is None:
        return None
    return Routing(
        type=_int(element, "Type"),
        outputs=tuple(_int(o, "Value") for o in element.iterfind("OutputList/Output")),
        rs232_port=_int(element, "RS232SystemPort", 0),
        input_mapping=_int(element, "EventInputMapping", 0),
        conditions=tuple(
            Condition(
                type=_int(c, "Type"),
                trigger=_int(c, "Trigger"),
                value=_int(c, "Value"),
                logical_operator=_int(c, "LogicalOperator"),
            )
            for c in element.iterfind("ConditionList/Condition")
        ),
        other_children=any(child.tag not in ("OutputList", "ConditionList") for child in element),
    )


def _data(element: ET.Element | None) -> bytes:
    if element is None or not element.text:
        return b""
    try:
        data = base64.b64decode("".join(element.text.split()), validate=True)
    except binascii.Error as exc:
        raise DdpError(f"<Data> is not base64: {exc}") from exc
    if len(data) != _int(element, "Length", len(data)):
        raise DdpError(f"<Data Length={element.get('Length')}> holds {len(data)} bytes")
    return data


def _command(element: ET.Element) -> Command:
    amp = element.get("AmpCmd")
    irs = tuple(_data(ir.find("Data")) for ir in element.iterfind("IR"))
    return Command(
        name=element.get("Name", ""),
        brand=element.get("Brand", ""),
        component=element.get("Component", ""),
        type=_int(element, "Type"),
        amp_command=int(amp) if amp else None,
        ir_bytes=sum(map(len, irs)),
        routing=_routing(element.find("RoutingInfo")),
        parameters=tuple(_int_text(p) for p in element.iterfind("Parameter")),
        irs=irs,
        repeat=_int(element, "Repeat", 0),
        delay_ms=_int(element, "DelayLength", 0),
        page=_ref(element.find("PageContext")),
    )


def _int_text(element: ET.Element) -> int:
    try:
        return int(element.text or "")
    except ValueError:
        raise DdpError(f"<{element.tag}>{element.text}</{element.tag}> is not a number") from None


def _macro(element: ET.Element) -> tuple[Command, ...]:
    return tuple(_command(c) for c in element.iterfind("Command"))


def _button(element: ET.Element) -> Button:
    items = element.findall("GTL/Item")
    if len(items) > 1:
        raise DdpError(f"button {element.get('ID')} has {len(items)} GTL items; expected one")
    macros = tuple(_macro(m) for m in items[0].iterfind("Macro")) if items else ()
    return Button(
        id=_int(element, "ID"),
        name=element.get("Name", ""),
        commands=tuple(c for macro in macros for c in macro),
        goes_to_pages=tuple(
            _int(p, "RefID")
            for p in [*element.iterfind("GTL/Item/PageContext"),
                      *element.iterfind("GTL/Item/Macro/Command/PageContext")]
        ),
        key=_int(element, "Key"),
        macros=macros,
        page_link=_ref(items[0].find("PageContext")) if items else None,
        icons=tuple(_int(icon, "RefID") for icon in element.iterfind("IconList/GTLView")),
        graphic_ids=tuple(_int(graphic, "RefID") for graphic in element.iterfind("Graphic[@RefID]")),
        inline_image=_inline_image(element.find("Graphic")),
    )


def _inline_image(graphic: ET.Element | None) -> bytes | None:
    if graphic is None or graphic.get("RefID") is not None:
        return None
    return _data(graphic.find("ImageData/Data")) or None


def _zone(element: ET.Element) -> Zone:
    pad = element.find("Keypad")
    keypad = None
    if pad is not None:
        keypad = Keypad(
            address=_int(pad, "Address"),
            backlight=_int(pad, "Backlight", 0),
            group_code=_int(pad, "GroupCode", 0),
            universal_page=_ref(pad.find("UniversalPage/PageContext")),
        )
    return Zone(
        key=_int(element, "Key"),
        name=element.get("Name", ""),
        keypad=keypad,
        rc68_macros=len(element.findall("RC68List/RC68/Macro")),
        rc68=tuple(
            (_int(rc, "CommandCode"), tuple(c for m in rc.iterfind("Macro") for c in _macro(m)))
            for rc in element.iterfind("RC68List/RC68")
        ),
        ir_loopback=_flag(element, "IrLoopBackEnabled"),
        preamp_volume=_int(element, "PreampVolume", 0),
        subzone_keypads=sum(_flag(k, "Value") for k in element.iterfind("SubZoneKeypadList/SubZoneKeypad")),
    )


def _flag(element: ET.Element | None, name: str) -> bool:
    return element is not None and _int(element, name, 0) != 0


def _rs232_settings(element: ET.Element) -> Rs232Settings:
    return Rs232Settings(
        baud_rate=_int(element, "BaudRate"),
        data_bits=_int(element, "DataBits"),
        stop_bits=_int(element, "StopBits"),
        parity=_int(element, "Parity"),
        driver_type=_int(element, "DriverType"),
        device_id=_int(element, "DeviceID", 0),
    )


def _rs232_port(element: ET.Element | None) -> Rs232Port | None:
    settings = element.find("RS232Settings") if element is not None else None
    if settings is None:
        return None
    router = settings.find("RS232Router")
    router_ports: dict[int, Rs232Settings] = {}
    if router is not None:
        for port in router.iterfind("RS232Settings"):
            router_ports[_int(port, "Port")] = _rs232_settings(port)
    return Rs232Port(
        settings=_rs232_settings(settings),
        router_enabled=_flag(settings, "RouterDefaultPortEnabled"),
        router_default_port=(
            _int(router, "RouterDefaultPort", 0) if _flag(router, "RouterDefaultPortEnabled") else None
        ),
        router=router_ports,
    )


def _options(element: ET.Element) -> Options:
    lockout = element.find("MonitorLockoutSettings")
    tuner = element.find("DualTuner")
    music = element.findall("MusicServer/Output")
    return Options(
        ir_routing=_flag(element, "IRRouting"),
        backlight=_int(element, "Backlight", 0),
        whole_house=_flag(lockout, "WholeHouseEnabled"),
        priority_lockout=_flag(lockout, "PriorityLockoutEnabled"),
        monitor_lockouts=sum(
            len(child) for child in element.iterfind("MonitorLockoutSettings/*")
        ),
        zone_links=tuple(
            (_int(item, "Zone1"), _int(item, "Zone2"), _int(item, "LinkType"))
            for item in element.iterfind("ZoneLinking/Item")
        ),
        dual_tuner=(
            (_int(tuner, "Output1Source", 0), _int(tuner, "Output2Source", 0)) if tuner is not None else None
        ),
        primary_audio_input=_flag(element.find("ZoneAudioInput"), "PrimaryAudioEnabled"),
        paging=_flag(element.find("PagingOptions"), "Enabled"),
        rs232_ports=(
            _rs232_port(element.find("Rs232Options/PrimaryRs232Port")),
            _rs232_port(element.find("Rs232Options/SecondaryRs232Port")),
        ),
        music_server_connected=any(
            _flag(output, "SourceConnectd") or _flag(output, "ZoneAudioConnected") for output in music
        ),
        iports_enabled=sum(_flag(port, "Enabled") for port in element.iterfind("iPortList/iPort")),
    )


def parse_ddp(data: bytes) -> Project:
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise DdpError(f"not XML: {exc}") from exc
    project = root.find("Project")
    if root.tag != "DragonDropIR" or project is None:
        raise DdpError(f"not a Dragon project (root element <{root.tag}>)")
    pages = {}
    for item in project.iterfind("Library/PageContext/Item"):
        page = Page(
            id=_int(item, "ID"),
            name=item.get("Name", ""),
            button_ids=tuple(_int(v, "RefID") for v in item.iterfind("GTLView")),
            key=_int(item, "Key"),
            include_universal=_int(item, "IncludeUniversal", 0) != 0,
        )
        pages[page.id] = page
    buttons = {b.id: b for b in map(_button, project.iterfind("Library/GTLView/Item"))}
    icon_graphics = {
        buttons[icon].graphic_ids[0]
        for button in buttons.values()
        for icon in button.icons
        if icon in buttons and buttons[icon].graphic_ids
    }
    images = {
        _int(item, "ID"): _data(item.find("ImageData/Data"))
        for item in project.iterfind("Library/Graphic/Item")
        if _int(item, "ID") in icon_graphics
    }
    options = project.find("Options")
    rs232 = project.find("Rs232List")
    return Project(
        dragon_version=root.get("DragonVersion", "?"),
        project_type=_int(project, "Type", -1),
        zones=tuple(_zone(z) for z in project.iterfind("Zone")),
        pages=pages,
        buttons=buttons,
        graphics=len(project.findall("Library/Graphic/Item")),
        expanded=options is not None and _int(options, "Expanded", 0) != 0,
        sense_macros=len(project.findall("SenseSetup//Macro")) + len(project.findall("SenseSetup//Command")),
        rs232_entries=len(rs232) if rs232 is not None else 0,
        options=_options(options) if options is not None else None,
        sense_debounce={
            _int(sense, "Key"): _int(sense, "DebounceSetting", 3)
            for sense in project.iterfind("SenseSetup/Triggers/SenseSetup")
        },
        page_order=_page_order(project),
        images=images,
    )


def _page_order(project: ET.Element) -> tuple[int, ...]:
    order: dict[int, None] = {}
    for element in project.iter("PageContext"):
        if element.get("RefID") is not None:
            order.setdefault(_int(element, "RefID"))
        for item in element.iterfind("Item"):
            order.setdefault(_int(item, "ID"))
    return tuple(order)


def load_ddp(path: Path) -> Project:
    return parse_ddp(path.read_bytes())


XML_DECLARATION = '<?xml version="1.0"?>'
DATATYPES_PREFIXES = {"urn:schemas-microsoft-com:datatypes": "dt"}


def write_ddp(root: ET.Element) -> bytes:
    """Serialize a parsed .ddp the way Dragon's MSXML saves it: the `dt` namespace declared on
    each element that uses it, `/>` for empty elements, and CRLF line ends. Unchanged projects
    come back byte for byte; checked on seven files Dragon wrote, formats 2 and 4."""
    out = [XML_DECLARATION, "\n"]
    _write_element(root, out)
    out.append("\n")
    return "".join(out).replace("\n", "\r\n").encode()


def element_text(element: ET.Element) -> str:
    """One element as `write_ddp` would write it: equal text means Dragon saved equal XML."""
    out: list[str] = []
    _write_element(element, out)
    return "".join(out)


def _write_element(element: ET.Element, out: list[str]) -> None:
    declarations: dict[str, None] = {}
    attributes = []
    for key, value in element.attrib.items():
        name = key
        if key.startswith("{"):
            uri, local = key[1:].split("}")
            prefix = DATATYPES_PREFIXES.get(uri)
            if prefix is None:
                raise DdpError(f"<{element.tag}> uses namespace {uri}, which Dragon does not write")
            declarations[f' xmlns:{prefix}="{uri}"'] = None
            name = f"{prefix}:{local}"
        attributes.append(f' {name}="{_escape(value, quote=True)}"')
    out.append(f"<{element.tag}{''.join(declarations)}{''.join(attributes)}")
    if element.text is None and len(element) == 0:
        out.append("/>")
        return
    out.append(">" + _escape(element.text or ""))
    for child in element:
        _write_element(child, out)
        out.append(_escape(child.tail or ""))
    out.append(f"</{element.tag}>")


def _escape(text: str, quote: bool = False) -> str:
    text = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return text.replace('"', "&quot;") if quote else text


def summarize(project: Project) -> str:
    commands = sum(len(b.commands) for b in project.buttons.values())
    ir_codes = sum(1 for b in project.buttons.values() for c in b.commands if c.ir_bytes)
    lines = [
        f"Dragon {project.dragon_version}, project type {project.project_type}",
        f"{len(project.pages)} keypad pages, {len(project.buttons)} buttons/graphics, "
        f"{commands} macro commands ({ir_codes} IR/serial codes), {project.graphics} images",
        "",
        "Zone  Name                  Keypad addr  Start page  RC68 macros",
    ]
    for zone in project.zones:
        pad = zone.keypad
        address = str(pad.address) if pad else "-"
        start = str(pad.universal_page) if pad and pad.universal_page is not None else "-"
        lines.append(
            f"{zone.key:>4}  {zone.name[:20]:<20}  {address:>11}  {start:>10}  {zone.rc68_macros:>11}"
        )
    return "\n".join(lines)
