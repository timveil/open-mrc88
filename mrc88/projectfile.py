"""The editable text project: a TOML view of a Dragon .ddp, applied back onto that .ddp.

`project_view` reads the settings this port can change, and `render_toml` writes them as
`project.toml` (`export_project` does both). `apply_project` sets them in the base .ddp and
leaves everything else as Dragon wrote it (`ddp.write_ddp`), so the result still opens in
Dragon and compiles through the same builder. `load_project` gives the view with a TOML's
edits in place, for the browser editor.
"""
from __future__ import annotations

import base64
import copy
import io
import re
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from .ddp import DdpError, element_text, write_ddp
from .icons import ICON_HEIGHT, ICON_WIDTH, IconError, png_pixels

# PreampVolumeType and the link types, as Marshal.dll's enums number them.
PREAMP_TYPES = {"variable": 0, "fixed": 1, "subzone": 2}  # evPreampVol_*
LINK_TYPES = {"dynamic": 1, "static": 2}  # evLinkDynamic, evLinkStatic; evLinkNone is 0
BASE64_LINE = 72  # MSXML wraps bin.base64 data at 72 characters
ICON_DIR = "icons"

# The RS-232 ports' DriverType (GetFirmwareDriverId maps it to the firmware's driver byte).
# Only off and control can be set here: the others need settings this format doesn't edit.
PORTS = {"primary": "PrimaryRs232Port", "secondary": "SecondaryRs232Port"}
PORT_DRIVERS = {"off": 0, "control": 1, "dual tuner": 2, "music server": 6, "ipod dock": 7}
SETTABLE_DRIVERS = ("off", "control")

TOP_LEVEL_KEYS = {"base", "links", "ports", "zones", "icons", "commands", "buttons"}
ZONE_KEYS = {"name", "preamp", "ir_loopback"}

T = TypeVar("T")

# CmdRoutingOutputType (Marshal.dll's evRoute*).
ROUTES = {"none": 0, "zone": 1, "source": 2, "current zone": 3, "current source": 4,
          "serial port": 5, "ir": 6, "rf": 7}
COMMAND_KINDS = {1: "ir", 3: "delay", 6: "amp", 13: "rs232", 14: "ir library"}
XANTECH_BRAND = "Xantech"
# Physical keypad buttons by GTLView Key: from the button positions on Dragon's keypad drawing
# and the commands it pre-programs (Toggle Pwr on 13, Toggle Mute on 15) [inferred].
KEY_NAMES = {
    1: "VOL +", 2: "VOL -", **{3 + i: f"SOURCE {i + 1}" for i in range(8)}, 11: "CH +", 12: "CH -",
    13: "POWER", 14: "STATUS", 15: "MUTE", 16: "PAUSE", 17: "STOP", 18: "FF", 19: "REW",
    20: "SELECT/PLAY",
}
MACROS = ("press", "hold")  # a button's first and second <Macro>
EDITABLE = {"name", "params", "route", "outputs", "port", "repeat", "delay_ms"}
FIXED = {"kind", "amp", "device", "codes", "page", "conditions"}

HEADER = """\
# MRC88 project. Edit the values below, then run one of:
#   python3 -m mrc88 apply project.toml --out NEW.ddp
#   python3 -m mrc88 upload project.toml --port DEVICE
# Everything not listed here is kept from the base project. Zone names are only shown in
# Dragon; the keypads show the source icons.
"""


LAYOUT_CHANGE = "layout: rewritten the way Dragon saves it, with the same content"


class ProjectFileError(Exception):
    """The text project cannot be applied to its base .ddp as written."""


@dataclass
class Applied:
    """The result of applying a text project."""

    ddp: bytes
    base: Path
    changes: list[str] = field(default_factory=list)


@dataclass
class Button:
    """A keypad button: its key and the command names its press and hold run."""

    key: int
    press: list[str]
    hold: list[str]


@dataclass
class Page:
    """A keypad page and the buttons it defines itself, in key order. `home` is the zone home
    page whose buttons it also shows (Dragon's IncludeUniversal)."""

    id: str
    title: str
    zone: int | None
    home: str | None
    buttons: list[str]


@dataclass
class Icon:
    """A source icon: its PNG, where the TOML keeps it, and the source keys that show it."""

    path: str
    image: bytes
    keys: list[int]


@dataclass
class ProjectView:
    """The editable settings of a project, as `project.toml` lists them."""

    links: list[dict[str, object]]
    ports: dict[str, str]
    zones: dict[str, dict[str, object]]
    commands: dict[str, dict[str, object]]
    pages: list[Page]
    buttons: dict[str, Button]
    icons: dict[str, Icon]


# --- export ------------------------------------------------------------------------------


def export_project(ddp: bytes, base: str) -> tuple[str, dict[str, bytes]]:
    """The TOML text for a .ddp, and the icon PNGs it refers to (path -> bytes). `base` is the
    .ddp's path as the TOML should name it, relative to the TOML's folder."""
    view = project_view(ddp)
    return render_toml(view, base), {icon.path: icon.image for icon in view.icons.values()}


def project_view(ddp: bytes) -> ProjectView:
    """The editable settings of a Dragon-saved .ddp."""
    project = _dragon_root(ddp).find("Project")
    views = _views(project)
    catalogue = _catalogue(views)
    homes = {
        zone.find("Keypad/UniversalPage/PageContext").get("RefID", ""): _int(zone, "Key")
        for zone in project.iterfind("Zone") if zone.find("Keypad/UniversalPage/PageContext") is not None
    }
    pages = []
    for page_id, title, zone in _page_order(project, views):
        element = project.find(f"Library/PageContext/Item[@ID='{page_id}']")
        home = next((h for h, z in homes.items() if z == zone), None)
        includes = element is not None and element.get("IncludeUniversal") == "1" and page_id not in homes
        pages.append(Page(page_id, title, zone, home if includes else None, _page_buttons(project, page_id, views)))
    buttons = {}
    for page in pages:
        for view_id in page.buttons:
            item = views[view_id].find("GTL/Item")
            macros = item.findall("Macro") if item is not None else []
            names = [[catalogue.name_of[element_text(c)] for c in macro] for macro in macros[: len(MACROS)]]
            names += [[]] * (len(MACROS) - len(names))
            buttons.setdefault(view_id, Button(_int(views[view_id], "Key"), *names))
    return ProjectView(
        links=[{"zones": [a, b], "type": _name_of(LINK_TYPES, kind)} for (a, b), kind in _links(project).items()],
        ports={name: _port_driver(port) for name, port in _ports(project).items()},
        zones={
            zone.get("Key", ""): {
                "name": zone.get("Name", ""),
                "preamp": _name_of(PREAMP_TYPES, _int(zone, "PreampVolume")),
                "ir_loopback": bool(_int(zone, "IrLoopBackEnabled")),
            }
            for zone in project.iterfind("Zone")
        },
        commands={name: _command_view(element) for name, element in catalogue.by_name.items()},
        pages=pages,
        buttons=buttons,
        icons={
            view_id: Icon(f"{ICON_DIR}/{view_id}.png", _image(project, views, view_id), sorted(keys))
            for view_id, keys in _icon_keys(project, views).items()
        },
    )


def render_toml(view: ProjectView, base: str) -> str:
    """`project.toml` for a view; `base` names the .ddp, relative to the TOML's folder."""
    lines = [HEADER, f"base = {_string(base)}", ""]
    lines += [
        "# Linked zones share power and source; each keeps its own volume and mute.",
        '# type is "dynamic" or "static". Remove an entry to unlink.',
        "links = [",
        *(f"    {_inline(link)}," for link in view.links),
        "]",
        "",
    ]
    if view.ports:
        lines += [
            '# RS-232 ports: "control" answers the text control protocol automation systems use',
            '# (docs/mrc88-control-protocol.md), "off" ignores what the port receives. The primary',
            "# port is the rear COM PORT. Other drivers are shown but can't be changed here.",
            "[ports]",
            *(f"{name} = {_string(driver)}" for name, driver in view.ports.items()),
            "",
        ]
    lines += ['# preamp is "variable", "fixed" or "subzone".']
    for key, zone in view.zones.items():
        lines += [
            f"[zones.{key}]",
            f"name = {_string(zone['name'])}",
            f"preamp = {_string(zone['preamp'])}",
            f"ir_loopback = {'true' if zone['ir_loopback'] else 'false'}",
            "",
        ]
    lines += [
        "# Commands, used by name in the buttons' press and hold lists. Editing one here changes",
        "# it on every button that uses it. To change it on one button only, add a new command",
        '# with like = "NAME" and the fields to change, and use its name on that button.',
        f"# Editable: {', '.join(sorted(EDITABLE))}. route is one of: {', '.join(ROUTES)}.",
        "[commands]",
        *(f"{_string(name)} = {_inline(command)}" for name, command in view.commands.items()),
        "",
        "# Buttons: press and hold list command names in order. A hold needs a press.",
        "[buttons]",
    ]
    listed: set[str] = set()  # a button on several pages is listed at the first
    for page in view.pages:
        buttons = [b for b in page.buttons if b not in listed]
        listed.update(buttons)
        if not buttons:
            continue
        lines.append(f"# page {page.id}: {page.title}")
        for view_id in buttons:
            button = view.buttons[view_id]
            entry = {kind: getattr(button, kind) for kind in MACROS}
            lines.append(f"{view_id} = {_inline(entry)}  # {key_name(button.key)}")
    lines.append("")
    if view.icons:
        lines.append("# Source icons: 31 x 9 PNG images; a pixel is lit where it is black.")
    for view_id, icon in view.icons.items():
        shown = ", ".join(map(str, icon.keys))
        lines += [f"[icons.{view_id}]", f"image = {_string(icon.path)}  # source button key {shown}", ""]
    return "\n".join(lines)


def key_name(key: int) -> str:
    """The physical keypad button for a GTLView key [inferred]."""
    return KEY_NAMES.get(key, f"key {key}")


# --- apply -------------------------------------------------------------------------------


def read_settings(path: Path) -> dict:
    """A `project.toml`, parsed, with its top-level keys and base checked."""
    return parse_settings(path.read_bytes(), str(path))


def parse_settings(text: bytes, where: str) -> dict:
    """`read_settings` for a TOML already read; `where` names it in errors."""
    try:
        settings = tomllib.loads(text.decode())
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ProjectFileError(f"{where}: {exc}") from exc
    _check_keys(settings, TOP_LEVEL_KEYS, where)
    if not isinstance(settings.get("base"), str):
        raise ProjectFileError(f"{where}: base must name the project's .ddp file")
    return settings


def apply_project(path: Path) -> Applied:
    """Apply the TOML project at `path` to its base .ddp."""
    return apply_settings(read_settings(path), path.parent)


def load_project(path: Path) -> tuple[ProjectView, Applied]:
    """The base project's view with the TOML's edits in place, and the applied result; raises
    as `apply_project` does when the TOML cannot be applied."""
    return view_with_settings(read_settings(path), path.parent)


def view_with_settings(
    settings: dict, folder: Path, images: dict[str, bytes] | None = None
) -> tuple[ProjectView, Applied]:
    """`load_project` for settings already parsed; relative paths start at `folder`. `images`
    gives icon PNGs by view ID to use in place of the files the settings name."""
    images = images or {}
    applied = apply_settings(settings, folder, images)
    view = project_view(applied.base.read_bytes())
    if "links" in settings:
        view.links = settings["links"]
    view.ports.update(_table(settings, "ports"))
    for key, values in _table(settings, "zones").items():
        view.zones[key].update(values)
    base_commands = {name: dict(command) for name, command in view.commands.items()}
    for name, values in _table(settings, "commands").items():
        # like copies the base project's command, as apply does, not an edited one
        view.commands[name] = base_commands[values.get("like", name)] | values
    for view_id, entry in _table(settings, "buttons").items():
        for kind in MACROS:
            if kind in entry:
                setattr(view.buttons[view_id], kind, list(entry[kind]))
    for view_id, values in _table(settings, "icons").items():
        view.icons[view_id].path = values["image"]
        view.icons[view_id].image = images.get(view_id) or (folder / values["image"]).read_bytes()
    return view, applied


def apply_settings(settings: dict, folder: Path, images: dict[str, bytes] | None = None) -> Applied:
    """Apply parsed TOML settings to their base .ddp; relative paths start at `folder`.
    `images` gives icon PNGs by view ID to use in place of the files the settings name."""
    images = images or {}
    base = (folder / settings["base"]).resolve()
    ddp = base.read_bytes()
    root = _dragon_root(ddp)
    project = root.find("Project")
    applied = Applied(ddp=b"", base=base)
    if write_ddp(root) != ddp:
        applied.changes.append(LAYOUT_CHANGE)

    if "links" in settings:
        _apply_links(project, settings["links"], applied)
    _apply_ports(project, _table(settings, "ports"), applied)
    zones = {zone.get("Key"): zone for zone in project.iterfind("Zone")}
    for key, values in _table(settings, "zones").items():
        _apply_zone(_find(zones, key, "zone"), key, values, applied)
    views = _views(project)
    _apply_actions(project, views, settings, applied)
    icon_keys = _icon_keys(project, views)
    written: dict[int, bytes] = {}
    for view_id, values in _table(settings, "icons").items():
        _find(icon_keys, view_id, "icon")
        _check_keys(values, {"image"}, f"icons.{view_id}")
        path = _text(values, "image", f"icons.{view_id}")
        image = images[view_id] if view_id in images else (folder / path).read_bytes()
        _check_icon(image, f"icons.{view_id}")
        data = _image_data(project, views, view_id)
        if written.setdefault(id(data), image) != image:
            raise ProjectFileError(f"icons.{view_id}: shares its image with another icon given a different one")
        if _decode(data) != image:
            data.text = "\n".join(_wrap(base64.b64encode(image).decode()))
            data.set("Length", str(len(image)))
            applied.changes.append(f"icon {view_id}: new image")

    applied.ddp = write_ddp(root)
    return applied


def _apply_links(project: ET.Element, entries: object, applied: Applied) -> None:
    if not isinstance(entries, list):
        raise ProjectFileError("links must be a list")
    zones = {_int(zone, "Key") for zone in project.iterfind("Zone")}
    wanted: dict[tuple[int, int], int] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ProjectFileError(f"links: {entry!r} is not a table")
        _check_keys(entry, {"zones", "type"}, "links entry")
        pair = entry.get("zones")
        if not (isinstance(pair, list) and len(pair) == 2 and all(type(z) is int and z in zones for z in pair)
                and pair[0] != pair[1]):
            raise ProjectFileError(f"links: zones {pair!r} must be two different zones of the project")
        kind = LINK_TYPES.get(entry.get("type"))
        if kind is None:
            raise ProjectFileError(f"links {pair}: type must be one of {', '.join(LINK_TYPES)}")
        key = (min(pair), max(pair))
        if key in wanted:
            raise ProjectFileError(f"links: zones {key[0]} and {key[1]} are linked twice")
        wanted[key] = kind
    if wanted == _links(project):
        return
    linking = project.find("Options/ZoneLinking")
    if linking is None:
        raise ProjectFileError("the base project has no <Options><ZoneLinking>")
    for item in list(linking):
        linking.remove(item)
    linking.text = None
    for (first, second), kind in wanted.items():
        ET.SubElement(linking, "Item", {"Zone1": str(first), "Zone2": str(second), "LinkType": str(kind)})
    applied.changes.append(
        "links: " + (", ".join(f"{a}-{b} {_name_of(LINK_TYPES, k)}" for (a, b), k in wanted.items()) or "none")
    )


def _ports(project: ET.Element) -> dict[str, ET.Element]:
    """The ports' <RS232Settings>, under Options/Rs232Options, for the ports the project has."""
    ports = {}
    for name, tag in PORTS.items():
        settings = project.find(f"Options/Rs232Options/{tag}/RS232Settings")
        if settings is not None:
            ports[name] = settings
    return ports


def _port_driver(settings: ET.Element) -> str:
    driver = _int(settings, "DriverType")
    for name, number in PORT_DRIVERS.items():
        if number == driver:
            return name
    return f"type {driver}"


def _apply_ports(project: ET.Element, values: dict, applied: Applied) -> None:
    ports = _ports(project)
    _check_keys(values, set(PORTS), "ports")
    for name, driver in values.items():
        settings = _find(ports, name, "RS-232 port")
        current = _port_driver(settings)
        if driver == current:
            continue
        if driver not in SETTABLE_DRIVERS or current not in SETTABLE_DRIVERS:
            raise ProjectFileError(
                f"ports.{name}: can only switch between {' and '.join(SETTABLE_DRIVERS)} (the port is {current})"
            )
        # CDEPrjRs232PortSettings::serialize: the port's RouterDefaultPortEnabled is the router
        # switch; with a router, each of its 8 ports has its own driver.
        if _int(settings, "RouterDefaultPortEnabled"):
            raise ProjectFileError(f"ports.{name}: the port drives an RS-232 router, which this format doesn't edit")
        _set_number(settings, "DriverType", PORT_DRIVERS[driver], f"port {name}: {driver}", applied)


def _apply_zone(zone: ET.Element, key: str, values: dict, applied: Applied) -> None:
    where = f"zones.{key}"
    _check_keys(values, ZONE_KEYS, where)
    if "name" in values:
        _apply_name(zone, f"zone {key}", values["name"], applied)
    if "preamp" in values:
        preamp = PREAMP_TYPES.get(values["preamp"])
        if preamp is None:
            raise ProjectFileError(f"{where}: preamp must be one of {', '.join(PREAMP_TYPES)}")
        _set_number(zone, "PreampVolume", preamp, f"zone {key}: preamp {values['preamp']}", applied)
    if "ir_loopback" in values:
        if not isinstance(values["ir_loopback"], bool):
            raise ProjectFileError(f"{where}: ir_loopback must be true or false")
        on = values["ir_loopback"]
        _set_number(zone, "IrLoopBackEnabled", int(on), f"zone {key}: IR loopback {'on' if on else 'off'}", applied)


def _apply_name(element: ET.Element, what: str, name: object, applied: Applied) -> None:
    if not isinstance(name, str):
        raise ProjectFileError(f"{what}: name must be a string")
    if any(ord(c) < 0x20 for c in name):
        raise ProjectFileError(f"{what}: name has a control character")
    if element.get("Name", "") != name:
        element.set("Name", name)
        applied.changes.append(f"{what}: name {name!r}")


def _set_number(element: ET.Element, attribute: str, value: int, change: str, applied: Applied) -> None:
    if _int(element, attribute) != value:
        element.set(attribute, str(value))
        applied.changes.append(change)


# --- button actions --------------------------------------------------------------------


@dataclass
class _Catalogue:
    by_name: dict[str, ET.Element] = field(default_factory=dict)
    name_of: dict[str, str] = field(default_factory=dict)  # element_text -> name


def _catalogue(views: dict[str, ET.Element]) -> _Catalogue:
    """Every distinct button command, named in the order the file first uses it. The names
    depend only on the base .ddp, so export and apply agree on them."""
    catalogue = _Catalogue()
    for view in views.values():
        for command in view.iterfind("GTL/Item/Macro/Command"):
            text = element_text(command)
            if text in catalogue.name_of:
                continue
            name = _command_name(command)
            unique, n = name, 1
            while unique in catalogue.by_name:
                n += 1
                unique = f"{name}-{n}"
            catalogue.by_name[unique] = command
            catalogue.name_of[text] = unique
    return catalogue


def _command_name(command: ET.Element) -> str:
    name = _slug(command.get("Name", "")) or f"type-{command.get('Type')}"
    if command.get("Brand", XANTECH_BRAND) == XANTECH_BRAND:
        return name
    device = _slug(f"{command.get('Brand', '')} {command.get('Component', '')}")
    return f"{device}/{name}" if device else name


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def _command_view(command: ET.Element) -> dict[str, object]:
    """The fields of a command the TOML shows."""
    kind = _int(command, "Type")
    view: dict[str, object] = {"kind": COMMAND_KINDS.get(kind, f"type {kind}"), "name": command.get("Name", "")}
    device = f"{command.get('Brand', '')} {command.get('Component', '')}".strip()
    if command.get("Brand", XANTECH_BRAND) != XANTECH_BRAND and device:
        view["device"] = device
    if command.get("AmpCmd"):
        view["amp"] = _int(command, "AmpCmd")
    parameters = command.findall("Parameter")
    if parameters:
        view["params"] = [_parameter(p) for p in parameters]
    page = command.find("PageContext")
    if page is not None:
        view["page"] = _int(page, "RefID")
    codes = command.findall("IR")
    if codes:
        view["codes"] = len(codes)
    if command.get("DelayLength") is not None:
        view["delay_ms"] = _int(command, "DelayLength")
    if command.get("Repeat") is not None:
        view["repeat"] = _int(command, "Repeat")
    routing = command.find("RoutingInfo")
    if routing is not None:
        view["route"] = _name_of(ROUTES, _int(routing, "Type"))
        outputs = [_int(o, "Value") for o in routing.iterfind("OutputList/Output")]
        if outputs:
            view["outputs"] = outputs
        if _int(routing, "Type") == ROUTES["serial port"]:
            view["port"] = _int(routing, "RS232SystemPort")
        conditions = routing.findall("ConditionList/Condition")
        if conditions:
            view["conditions"] = len(conditions)
    return view


def _parameter(element: ET.Element) -> int:
    try:
        return int(element.text or "")
    except ValueError:
        raise DdpError(f"<Parameter>{element.text}</Parameter> is not a number") from None


def _apply_actions(project: ET.Element, views: dict[str, ET.Element], settings: dict, applied: Applied) -> None:
    catalogue = _catalogue(views)
    commands = {name: _resolve_command(name, values, catalogue, applied)
                for name, values in _table(settings, "commands").items()}
    convention = _macro_key_convention(views)
    for view_id, entry in _table(settings, "buttons").items():
        where = f"buttons.{view_id}"
        view = _find(views, view_id, "button")
        _check_keys(entry, set(MACROS), where)
        items = view.findall("GTL/Item")
        if len(items) != 1:
            raise ProjectFileError(f"{where}: has {len(items)} GTL items; expected one")
        item = items[0]
        old = item.findall("Macro")
        wanted = []
        for i, kind in enumerate(MACROS):
            current = list(old[i]) if i < len(old) else []
            if kind not in entry:
                wanted.append(current)
                continue
            names = entry[kind]
            if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
                raise ProjectFileError(f"{where}: {kind} must be a list of command names")
            wanted.append([_command_for(n, commands, catalogue, where) for n in names])
        if len(old) > len(MACROS):
            raise ProjectFileError(f"{where}: has {len(old)} macros; expected at most two")
        if wanted[1] and not wanted[0]:
            raise ProjectFileError(f"{where}: a hold action needs a press action")
        if _texts(wanted) == _texts([list(m) for m in old] + [[]] * (len(MACROS) - len(old))):
            continue
        for macro in old:
            item.remove(macro)
        position = 0
        for i, macro_commands in enumerate(wanted):
            if not macro_commands:
                continue
            macro = ET.Element("Macro", dict(old[i].attrib) if i < len(old) else convention(i))
            macro.extend(copy.deepcopy(c) for c in macro_commands)
            item.insert(position, macro)
            position += 1
        before = _texts([list(m) for m in old] + [[]] * (len(MACROS) - len(old)))
        after = _texts(wanted)
        applied.changes.append(f"button {view_id}: " + ", ".join(
            kind if [catalogue.name_of.get(t) for t in before[i]] != entry.get(kind) else f"{kind} (edited command)"
            for i, kind in enumerate(MACROS) if before[i] != after[i]
        ))


def _texts(macros: list[list[ET.Element]]) -> list[list[str]]:
    return [[element_text(command) for command in macro] for macro in macros]


def _command_for(name: str, commands: dict[str, ET.Element], catalogue: _Catalogue, where: str) -> ET.Element:
    if name in commands:
        return commands[name]
    if name in catalogue.by_name:
        return catalogue.by_name[name]
    raise ProjectFileError(f"{where}: no command named {name!r}")


def _resolve_command(name: str, values: object, catalogue: _Catalogue, applied: Applied) -> ET.Element:
    """The command a [commands] entry describes: the base's own, or a `like` copy, edited."""
    where = f"commands.{_string(name)}"
    _check_keys(values, EDITABLE | FIXED | {"like"}, where)
    if "like" in values:
        source = catalogue.by_name.get(values["like"])
        if source is None:
            raise ProjectFileError(f"{where}: like names no command of the base project")
        if name in catalogue.by_name:
            raise ProjectFileError(f"{where}: like is only for new commands; this name is taken")
    elif name in catalogue.by_name:
        source = catalogue.by_name[name]
    else:
        raise ProjectFileError(f"{where}: not a command of the base project; add like = \"NAME\" to copy one")
    current = _command_view(source)
    for key in (k for k in values if k in FIXED):
        if values[key] != current.get(key):
            raise ProjectFileError(f"{where}: {key} cannot be changed; copy a command that has it with like")
    # in the TOML's order: a set's order changes from run to run
    edits = {key: value for key, value in values.items() if key in EDITABLE and value != current.get(key)}
    if not edits and "like" not in values:
        return source
    command = copy.deepcopy(source)
    command.tail = None
    _edit_command(command, edits, where)
    if edits:
        applied.changes.append(f"command {name}: " + ", ".join(f"{k} {v}" for k, v in edits.items()))
    return command


def _edit_command(command: ET.Element, edits: dict[str, object], where: str) -> None:
    routing = command.find("RoutingInfo")
    for key, value in edits.items():
        if key == "name":
            if not isinstance(value, str) or any(ord(c) < 0x20 for c in value):
                raise ProjectFileError(f"{where}: name must be text")
            command.set("Name", value)
        elif key == "params":
            parameters = command.findall("Parameter")
            if not (isinstance(value, list) and len(value) == len(parameters) and all(type(v) is int for v in value)):
                raise ProjectFileError(f"{where}: params must be {len(parameters)} whole numbers")
            for element, number in zip(parameters, value, strict=True):
                element.text = str(number)
        elif key == "repeat":
            if type(value) is not int or not 0 <= value <= 30:
                raise ProjectFileError(f"{where}: repeat must be 0-30")
            # Dragon writes Repeat first, and only when it is set.
            attributes = {k: v for k, v in command.attrib.items() if k != "Repeat"}
            command.attrib.clear()
            command.attrib.update(({"Repeat": str(value)} if value else {}) | attributes)
        elif key == "delay_ms":
            if command.get("DelayLength") is None or type(value) is not int or value < 0:
                raise ProjectFileError(f"{where}: delay_ms is a whole number, for delay commands only")
            command.set("DelayLength", str(value))
        else:
            if routing is None:
                raise ProjectFileError(f"{where}: has no routing to change")
            _edit_routing(routing, key, value, where)


def _edit_routing(routing: ET.Element, key: str, value: object, where: str) -> None:
    if key == "route":
        if value not in ROUTES:
            raise ProjectFileError(f"{where}: route must be one of {', '.join(ROUTES)}")
        routing.set("Type", str(ROUTES[value]))
    elif key == "port":
        if type(value) is not int or not 0 <= value <= 0xFF:
            raise ProjectFileError(f"{where}: port must be a whole number")
        routing.set("RS232SystemPort", str(value))
    elif key == "outputs":
        outputs = routing.find("OutputList")
        if outputs is None or not isinstance(value, list) or not all(type(v) is int and v >= 0 for v in value):
            raise ProjectFileError(f"{where}: outputs must be a list of whole numbers")
        for output in list(outputs):
            outputs.remove(output)
        outputs.text = None
        for number in value:
            ET.SubElement(outputs, "Output", {"Value": str(number)})


def _macro_key_convention(views: dict[str, ET.Element]) -> Callable[[int], dict[str, str]]:
    """Attributes for a new <Macro>, as this file's Dragon wrote them: Dragon 2.3.32 numbers
    press 1 and hold 2, 2.3.15 writes 0 on both, and older versions write no Key [inferred]."""
    keys = {macro.get("Key") for view in views.values() for macro in view.iterfind("GTL/Item/Macro")}
    if keys & {"1", "2"}:
        return lambda i: {"Key": str(i + 1)}
    if "0" in keys:
        return lambda i: {"Key": "0"}
    return lambda i: {}


def _page_order(project: ET.Element, views: dict[str, ET.Element]) -> list[tuple[str, str, int | None]]:
    """Pages with where they are reached from and their zone: each zone's home page, then its
    source pages, then any others."""
    pages = [page.get("ID", "") for page in project.iterfind("Library/PageContext/Item")]
    where: dict[str, tuple[str, int]] = {}
    for zone in project.iterfind("Zone"):
        home = zone.find("Keypad/UniversalPage/PageContext")
        if home is None:
            continue
        number = _int(zone, "Key")
        where.setdefault(home.get("RefID", ""), (f"zone {number} home page", number))
        for view_id in _page_buttons(project, home.get("RefID", ""), views):
            link = views[view_id].find("GTL/Item/PageContext")
            if link is not None:
                label = key_name(_int(views[view_id], "Key"))
                where.setdefault(link.get("RefID", ""), (f"zone {number}, {label} page", number))
    order = list(where)
    ordered = sorted(pages, key=lambda page: (page not in where, order.index(page) if page in where else 0))
    return [(page, *where.get(page, ("not reached from a zone's home page", None))) for page in ordered]


def _page_buttons(project: ET.Element, page_id: str, views: dict[str, ET.Element]) -> list[str]:
    page = project.find(f"Library/PageContext/Item[@ID='{page_id}']")
    refs = [ref.get("RefID", "") for ref in page.iterfind("GTLView")] if page is not None else []
    buttons = [ref for ref in refs if ref in views and views[ref].find("GTL") is not None]
    return sorted(buttons, key=lambda ref: _int(views[ref], "Key"))


# --- the .ddp ----------------------------------------------------------------------------


def is_dragon_layout(ddp: bytes) -> bool:
    """Whether rewriting this project unchanged gives back the same bytes."""
    return write_ddp(_dragon_root(ddp)) == ddp


def _dragon_root(ddp: bytes) -> ET.Element:
    """The parsed project, refused unless rewriting it unchanged gives back the same content:
    then an edit changes only what it names. The layout may differ (line ends, `dt` namespace
    declarations, ` />`); `write_ddp` gives the result Dragon's."""
    try:
        root = ET.fromstring(ddp)
    except ET.ParseError as exc:
        raise DdpError(f"not XML: {exc}") from exc
    if root.tag != "DragonDropIR" or root.find("Project") is None:
        raise DdpError(f"not a Dragon project (root element <{root.tag}>)")
    rewritten = write_ddp(root)
    # Canonical XML leaves the document type out, so look for one separately.
    if rewritten != ddp and (b"<!DOCTYPE" in ddp or _canonical(rewritten) != _canonical(ddp)):
        raise ProjectFileError("this .ddp holds something that rewriting it would lose, such as an XML "
                               "comment or document type, so it cannot be edited without changing more than the edits")
    return root


def _canonical(ddp: bytes) -> str:
    """Canonical XML (C14N 2.0) with comments: equal text means the same content."""
    return ET.canonicalize(from_file=io.BytesIO(ddp), with_comments=True)


def _links(project: ET.Element) -> dict[tuple[int, int], int]:
    """CDEPrjZoneLinkMrc: one type per pair in either order; a later item replaces it, type 0 unlinks."""
    links: dict[tuple[int, int], int] = {}
    for item in project.iterfind("Options/ZoneLinking/Item"):
        first, second, kind = (_int(item, name) for name in ("Zone1", "Zone2", "LinkType"))
        pair = (min(first, second), max(first, second))
        if kind == 0:
            links.pop(pair, None)
        elif kind in LINK_TYPES.values():
            links[pair] = kind
        else:
            raise ProjectFileError(f"zone link {first}-{second} has LinkType {kind}")
    return links


def _views(project: ET.Element) -> dict[str, ET.Element]:
    return {view.get("ID", ""): view for view in project.iterfind("Library/GTLView/Item")}


def _icon_keys(project: ET.Element, views: dict[str, ET.Element]) -> dict[str, set[int]]:
    """Icon views by ID, with the keys of the source buttons that show them."""
    keys: dict[str, set[int]] = {}
    for view in views.values():
        for icon in view.iterfind("IconList/GTLView"):
            keys.setdefault(icon.get("RefID", ""), set()).add(_int(view, "Key"))
    return dict(sorted(keys.items(), key=lambda item: int(item[0])))


def _image_data(project: ET.Element, views: dict[str, ET.Element], view_id: str) -> ET.Element:
    """The <Data> of an icon's first graphic: inline in format 2, else in the graphics library."""
    view = _find(views, view_id, "icon view")
    graphic = view.find("Graphic")
    if graphic is not None and graphic.get("RefID") is not None:
        graphic = project.find(f"Library/Graphic/Item[@ID='{graphic.get('RefID')}']")
    data = graphic.find("ImageData/Data") if graphic is not None else None
    if data is None:
        raise ProjectFileError(f"icon {view_id} has no image")
    return data


def _image(project: ET.Element, views: dict[str, ET.Element], view_id: str) -> bytes:
    return _decode(_image_data(project, views, view_id))


def _decode(data: ET.Element) -> bytes:
    return base64.b64decode("".join((data.text or "").split()))


def _check_icon(image: bytes, where: str) -> None:
    try:
        rows = png_pixels(image)
    except IconError as exc:
        raise ProjectFileError(f"{where}: {exc}") from exc
    if len(rows) != ICON_HEIGHT or any(len(row) != ICON_WIDTH for row in rows):
        raise ProjectFileError(f"{where}: an icon is {ICON_WIDTH} x {ICON_HEIGHT} pixels")


def _wrap(text: str) -> list[str]:
    return [text[i : i + BASE64_LINE] for i in range(0, len(text), BASE64_LINE)]


def _int(element: ET.Element, name: str) -> int:
    value = element.get(name) or "0"
    try:
        return int(value)
    except ValueError:
        raise DdpError(f"<{element.tag} {name}={value!r}> is not a number") from None


# --- TOML --------------------------------------------------------------------------------


def _string(value: str) -> str:
    """A TOML basic string."""
    out = []
    for c in value:
        if c in '"\\':
            out.append("\\" + c)
        elif ord(c) < 0x20 or ord(c) == 0x7F:
            out.append(f"\\u{ord(c):04x}")
        else:
            out.append(c)
    return '"' + "".join(out) + '"'


def _inline(values: dict[str, object]) -> str:
    """A TOML inline table of strings, whole numbers and lists of them."""
    def value(v: object) -> str:
        if isinstance(v, list):
            return "[" + ", ".join(map(value, v)) + "]"
        return _string(v) if isinstance(v, str) else str(v)

    return "{ " + ", ".join(f"{k} = {value(v)}" for k, v in values.items()) + " }"


def _name_of(names: dict[str, int], value: int) -> str:
    for name, number in names.items():
        if number == value:
            return name
    raise ProjectFileError(f"value {value} has no name in this format")


def _check_keys(values: object, allowed: set[str], where: str) -> None:
    if not isinstance(values, dict):
        raise ProjectFileError(f"{where} must be a table")
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ProjectFileError(f"{where}: unknown {', '.join(unknown)} (expected {', '.join(sorted(allowed))})")


def _table(settings: dict, name: str) -> dict[str, dict]:
    table = settings.get(name, {})
    if not isinstance(table, dict):
        raise ProjectFileError(f"{name} must be a table")
    return table


def _find(items: dict[str, T], key: str, what: str) -> T:
    if key not in items:
        raise ProjectFileError(f"the base project has no {what} {key}")
    return items[key]


def _text(values: dict, key: str, where: str) -> str:
    value = values[key]
    if not isinstance(value, str):
        raise ProjectFileError(f"{where}: {key} must be a string")
    return value
