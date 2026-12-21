"""Command line: python3 -m mrc88 <command> (--port DEVICE | --dry-run)."""
from __future__ import annotations

import argparse
import logging
import os
import secrets
import sys
import threading
import time
import webbrowser
from collections.abc import Callable
from pathlib import Path

from .build import BuildError
from .checksum import backup_crcs, describe
from .control import ControlClient, ControlError, ControlPort
from .ddp import DdpError, load_ddp, parse_ddp, summarize
from .errors import FirmwareFileError, ProtocolError, SimulationError, UnitTypeError
from .fdl import (
    EXTERNAL_RAM, INTERNAL_RAM, FdlFile, check_firmware_image, check_known_image, check_ram_image, find_image,
    load_fdl,
)
from .host import CONTROL_MAX, CONTROL_SYNTAX, Mrc88Host
from .ports import LoggedPort, Port, SerialPort
from .projectfile import (
    ICON_DIR, ProjectFileError, apply_project, export_project, is_dragon_layout, load_project,
)
from .recovery import RecoveryFormatError, unpack_recovery, write_backup
from .remote import (
    DEFAULT_HTTP_PORT, DEFAULT_TOKEN_FILE, RemoteConfigError, RemoteServer, load_names, load_source_icons,
    load_token, phone_host,
)
from .sim_server import serve
from .simulator import SimulatedControlPort, SimulatedMrc88, SimulatedPort, synthetic_images
from .tables import TableError
from .ui import UiServer, Uploader
from .upload import compile_project, log_changes, send_project

log = logging.getLogger("mrc88")

FLASH_COMMANDS = ("warm", "cold")
# The images each command uses, by role (fdl.DRAGON_PATHS).
COMMAND_IMAGES = {
    "warm": ("firmware", "updater"), "cold": ("firmware", "booter", "loader"), "verify": ("firmware",),
}


def build_parser() -> argparse.ArgumentParser:
    device = argparse.ArgumentParser(add_help=False)
    target = device.add_mutually_exclusive_group(required=True)
    target.add_argument("--port", help="serial device, e.g. /dev/cu.usbserial-XXXX")
    target.add_argument(
        "--dry-run", action="store_true", help="run against a simulated MRC88; touches no hardware"
    )
    device.add_argument("-v", "--verbose", action="store_true", help="print every byte on the wire")
    device.add_argument("--transcript", type=Path, help="write a byte-level transcript to this file")

    flash = argparse.ArgumentParser(add_help=False, parents=[device])
    flash.add_argument("--firmware-dir", type=Path,
                       help="Universal Dragon's Firmware folder, or a folder holding the files from it "
                            "(see 'Firmware files' in README.md)")
    flash.add_argument("--firmware", type=Path, help="the .fdl to use (default: v2.27 from --firmware-dir)")
    flash.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    parser = argparse.ArgumentParser(prog="python3 -m mrc88", description="Xantech MRC88 tools.")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("probe", parents=[device], help="handshake with the running unit, then disconnect")
    sub.add_parser("whoami", parents=[device], help="read the unit's type and firmware/keypad versions")
    checksums = sub.add_parser("checksums", parents=[device], help="read the unit's project and backup checksums")
    checksums.add_argument("--backup", type=Path, help="recovery.bin from 'backup': check it against the unit")
    backup = sub.add_parser("backup", parents=[device], help="download the project backup stored in the unit")
    backup.add_argument("--out", type=Path, help="folder to write to (default: mrc88-backup-<time>)")
    control = sub.add_parser(
        "control", parents=[device],
        help="send control-protocol messages (docs/mrc88-control-protocol.md) over the programming port",
    )
    control.add_argument("messages", nargs="+", metavar="MESSAGE", help="e.g. '!1PR1+' or '?1VO+' (quote them)")
    simulate = sub.add_parser("simulate", help="serve a simulated MRC88 on a serial device; save what the host sends")
    simulate.add_argument("--port", required=True, help="serial device (e.g. one end of a socat pty pair)")
    simulate.add_argument("--capture", type=Path, required=True, help="folder for received tables")
    simulate.add_argument("--backup", type=Path, help="recovery.bin to report as the stored project backup")
    simulate.add_argument("-v", "--verbose", action="store_true", help="print every byte on the wire")
    simulate.add_argument("--transcript", type=Path, help="write a byte-level transcript to this file")
    upload = sub.add_parser("upload", parents=[device], help="compile a .ddp or project.toml and send it to the unit")
    upload.add_argument("project", type=Path)
    upload.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    show = sub.add_parser("show", help="summarize a .ddp project file")
    show.add_argument("project", type=Path)
    export = sub.add_parser("export", help="write a .ddp's editable settings as project.toml and icon PNGs")
    export.add_argument("project", type=Path)
    export.add_argument("--out", type=Path, required=True, help="folder to write to (must not hold a project.toml)")
    apply = sub.add_parser("apply", help="apply a project.toml to its base .ddp and save the result")
    apply.add_argument("project", type=Path)
    apply.add_argument("--out", type=Path, required=True, help="the .ddp to write (must not exist)")
    ui = sub.add_parser("ui", help="view a project.toml in the browser (served on this machine only)")
    ui.add_argument("project", type=Path, help="the project.toml written by export")
    ui.add_argument("--http-port", type=int, default=0, help="local port to serve on (default: any free one)")
    ui.add_argument("--no-browser", action="store_true", help="print the address instead of opening it")
    unit = ui.add_mutually_exclusive_group()
    unit.add_argument("--port", help="serial device the page's Upload sends the saved project to")
    unit.add_argument("--dry-run", action="store_true", help="let Upload send to a simulated MRC88 instead")
    remote = sub.add_parser("remote", help="control the zones from a phone, through the rear COM PORT")
    line = remote.add_mutually_exclusive_group(required=True)
    line.add_argument("--port", help="serial device wired to the rear COM PORT, e.g. /dev/ttyUSB0")
    line.add_argument("--dry-run", action="store_true", help="control a simulated MRC88; touches no hardware")
    remote.add_argument("--names", type=Path, help="remote.toml naming the zones and sources to show")
    remote.add_argument("--project", type=Path,
                        help="the unit's .ddp or project.toml: show its keypad source icons")
    remote.add_argument("--listen", default="0.0.0.0", help="address to serve on (default: every interface)")
    remote.add_argument("--http-port", type=int, default=DEFAULT_HTTP_PORT, help=f"default {DEFAULT_HTTP_PORT}")
    remote.add_argument("--token-file", type=Path,
                        help=f"where the page's token is kept (default {DEFAULT_TOKEN_FILE}; "
                             "a dry run makes a new one)")
    remote.add_argument("-v", "--verbose", action="store_true", help="print every message on the wire")
    sub.add_parser("verify", parents=[flash],
                   help="compare the unit's program flash with a firmware file; the unit restarts afterwards")
    warm = sub.add_parser("warm", parents=[flash], help="upgrade a working unit (keeps the project)")
    warm.add_argument("--updater", type=Path, help="default: from --firmware-dir")
    cold = sub.add_parser("cold", parents=[flash], help="recovery upgrade from bootstrap mode (wipes the project)")
    cold.add_argument("--booter", type=Path, help="default: from --firmware-dir")
    cold.add_argument("--loader", type=Path, help="default: from --firmware-dir")
    cold.add_argument(
        "--i-know-this-is-an-mrc88", dest="confirmed_mrc88", action="store_true",
        help="required with --port: bootstrap mode cannot report the unit type, so cold cannot "
             "check it the way warm does. Confirm with 'whoami' first if the unit still boots; "
             "MRC88 firmware on an MRC88m will not work",
    )
    return parser


def configure_logging(verbose: bool, transcript: Path | None) -> None:
    log.handlers.clear()
    log.setLevel(logging.DEBUG)
    console = logging.StreamHandler(sys.stdout)
    console.setFormatter(logging.Formatter("%(message)s"))
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    log.addHandler(console)
    if transcript:
        handler = logging.FileHandler(transcript, mode="w")
        handler.setFormatter(logging.Formatter("%(message)s"))
        handler.setLevel(logging.DEBUG)
        log.addHandler(handler)


def load_image(args: argparse.Namespace, role: str) -> FdlFile:
    path = getattr(args, role)
    if path is None and args.firmware_dir is not None:
        path = find_image(args.firmware_dir, role)
    if path is not None:
        return load_fdl(path)
    if args.dry_run:
        log.info("No %s file given: using a synthetic one.", role)
        return synthetic_images()[role]
    raise FirmwareFileError(
        f"no {role} file given. Xantech's firmware is not included here: pass --firmware-dir with "
        "Universal Dragon's Firmware folder (see 'Firmware files' in README.md)"
    )


def load_images(args: argparse.Namespace) -> dict[str, FdlFile]:
    images = {role: load_image(args, role) for role in COMMAND_IMAGES.get(args.command, ())}
    for role, image in images.items():
        if role == "firmware":
            check_firmware_image(image)
        elif role == "booter":
            check_ram_image(image, INTERNAL_RAM, 0x200)
        else:
            check_ram_image(image, EXTERNAL_RAM, 0x1000)
        if not args.dry_run:
            check_known_image(role, image)
    return images


def confirm_real_flash(args: argparse.Namespace, images: dict[str, FdlFile]) -> bool:
    fw = images["firmware"]
    print(f"\nAbout to {args.command}-upgrade the MRC88 on {args.port}")
    print(f"  firmware: {fw.path} ({len(fw.segments)} segments, {fw.size} bytes)")
    if args.command == "cold":
        print("  A cold upgrade erases the project; you will need to transfer it again.")
    if not args.yes and input("Type 'flash' to continue: ").strip() != "flash":
        return False
    if args.command == "cold":
        print("\n1. Power the MRC88 off.")
        print("2. Press and hold the LEVEL RESET switch on the front panel.")
        print("3. Keep holding it while turning the unit back on.")
        input("4. Press Enter when ready. ")
    return True


def confirm_verify(args: argparse.Namespace) -> bool:
    print(f"\nAbout to read back the firmware of the MRC88 on {args.port}")
    print("  This runs a small program in the unit's RAM. The program never writes flash, but loading")
    print("  it makes the firmware rewrite the first 256 bytes of project storage with the same data,")
    print("  as Dragon's own upgrade does. Take a backup first, and don't cut the power.")
    print("  Audio stops for about 5 minutes and the unit restarts at the end.")
    return args.yes or input("Type 'verify' to continue: ").strip() == "verify"


def verify_simulation(device: SimulatedMrc88, args: argparse.Namespace, images: dict[str, FdlFile]) -> None:
    if device.flashed != images["firmware"].segments:
        raise SimulationError("simulated flash contents differ from the firmware file")
    ram_image = images["updater" if args.command == "warm" else "loader"].segments[0].data
    if bytes(device.external_ram) != ram_image:
        raise SimulationError("simulated $7000 RAM differs from the loader/updater file")
    if args.command == "cold" and bytes(device.internal_ram) != images["booter"].segments[0].data:
        raise SimulationError("simulated internal RAM differs from the boot loader file")
    log.info("Dry run OK: the simulated unit received every segment and its flash "
             "image matches %s exactly.", images["firmware"].path.name)


# --- commands ---------------------------------------------------------------------------


def do_probe(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    host.probe()
    log.info("Handshake OK: the unit answered the programming sync.")
    return 0


def do_whoami(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    info = host.who_am_i()
    log.info("Unit type %#06x (%s), firmware %s", info.unit_type,
             info.model or "unknown: not a plain MRC88", info.firmware_version)
    if info.hc05_version is not None:
        log.info("Keypad bus controller (HC05): version byte %#04x", info.hc05_version)
    for (zone, slot), version in sorted(info.keypad_versions.items()):
        log.info("  zone %d keypad %d: version %s", zone, slot, version)
    log.info("Raw reply (%d bytes): %s", len(info.raw), info.raw.hex(" "))
    return 0


def do_checksums(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    data = host.checksums()
    if len(data) != 8:
        log.error("Unexpected %d-byte reply: %s", len(data), data.hex(" "))
        return 1
    reported = describe(data)
    for name, value in reported.items():
        log.info("%-15s %04X", name, value)
    if args.backup is None:
        return 0
    computed = dict(zip(("backup block 1", "backup block 2"), backup_crcs(args.backup.read_bytes()), strict=True))
    matches = all(reported[name] == value for name, value in computed.items())
    log.info("%s: computed %s -> %s", args.backup,
             " ".join(f"{v:04X}" for v in computed.values()), "match" if matches else "MISMATCH")
    return 0 if matches else 1


def do_control(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    messages = [message.encode("ascii", "replace") for message in args.messages]
    bad = [m.decode() for m in messages if len(m) > CONTROL_MAX or not CONTROL_SYNTAX.fullmatch(m)]
    if bad:
        log.error("Error: not a control message: %s. A message is '!' or '?', letters and digits, "
                  "then '+', e.g. '!1PR1+'.", ", ".join(bad))
        return 1
    status = 0
    for message in messages:
        reply = host.control(message)
        log.info("%s -> %s", message.decode(), reply.decode("ascii", "replace"))
        if reply == b"ERROR":
            status = 1
    return status


def do_backup(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    sizes = host.recovery_sizes()
    if sizes.kind == 0:
        log.error("The unit holds no project backup. It was probably programmed with software "
                  "that does not store one, or never programmed.")
        return 1
    log.info("Backup stored in the unit: %d + %d + %d bytes", sizes.first, sizes.second, sizes.third)
    raw = host.read_recovery(sizes)
    out_dir = args.out or Path(f"mrc88-backup-{time.strftime('%Y%m%d-%H%M%S')}")
    try:
        files = unpack_recovery(raw)
    except RecoveryFormatError as exc:
        write_backup(out_dir, raw, {})
        log.error("Saved the raw backup to %s, but could not unpack it: %s", out_dir / "recovery.bin", exc)
        return 1
    for path in write_backup(out_dir, raw, files):
        log.info("Wrote %s", path)
    for name, content in files.items():
        if name.lower().endswith(".ddp"):
            log.info("\n%s", summarize(parse_ddp(content)))
    return 0


def do_upload(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    """Compile first, so a project this port cannot build never reaches the unit."""
    compiled = compile_project(args.project)
    if not args.dry_run:
        print(f"\nAbout to replace the project in the MRC88 on {args.port} with {args.project}")
        if not args.yes and input("Type 'upload' to continue: ").strip() != "upload":
            log.info("Aborted; nothing was sent.")
            return 1
    return 0 if send_project(host, compiled) else 1


def do_export(args: argparse.Namespace) -> int:
    toml = args.out / "project.toml"
    if toml.exists():
        raise FileExistsError(f"{toml} already exists")
    base = os.path.relpath(args.project.resolve(), args.out.resolve())
    ddp = args.project.read_bytes()
    text, files = export_project(ddp, Path(base).as_posix())
    (args.out / ICON_DIR).mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        with (args.out / name).open("xb") as handle:
            handle.write(data)
    toml.write_text(text)
    log.info("Wrote %s and %d icons in %s", toml, len(files), args.out / ICON_DIR)
    if not is_dragon_layout(ddp):
        log.info("%s isn't laid out the way Dragon saves it. Its content can be edited, and apply and "
                 "upload rewrite it in Dragon's layout.", args.project)
    return 0


def do_apply(args: argparse.Namespace) -> int:
    applied = apply_project(args.project)
    log_changes(applied.base, applied.changes)
    parse_ddp(applied.ddp)
    with args.out.open("xb") as handle:
        handle.write(applied.ddp)
    log.info("Wrote %s", args.out)
    return 0


def do_ui(args: argparse.Namespace) -> int:
    load_project(args.project)  # refuse a TOML that cannot be applied before serving it
    server = UiServer(args.project, args.http_port, ui_uploader(args))
    log.info("Serving %s at %s (Ctrl-C to stop)", args.project, server.url)
    if server.uploader is not None:
        log.info("Upload sends the saved project to %s", server.uploader.target)
    if not args.no_browser:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        wait_for_upload(server.uploader)
        log.info("Stopped.")
    finally:
        server.server_close()
    return 0


def wait_for_upload(uploader: Uploader | None) -> None:
    """Stopping mid-upload would leave the unit with part of a project, so let it finish."""
    # A request already being handled could start one after this, so stop new starts first.
    if uploader is None or not uploader.stop():
        return
    log.warning("Waiting for the upload to finish; Ctrl-C again stops it now and may leave the unit "
                "with part of a project.")
    try:
        uploader.wait()
    except KeyboardInterrupt:
        log.error("Upload interrupted: upload the project again before using the unit.")


def ui_uploader(args: argparse.Namespace) -> Uploader | None:
    """What the page's Upload sends to: the serial device given, a simulated unit, or nothing."""
    if args.dry_run:
        return Uploader("a simulated MRC88 (dry run)", lambda: SimulatedPort(SimulatedMrc88()))
    if args.port:
        return Uploader(args.port, lambda: SerialPort(args.port))
    return None


def do_remote(args: argparse.Namespace) -> int:
    names = load_names(args.names, load_source_icons(args.project) if args.project else None)
    if args.dry_run:
        port: ControlPort = SimulatedControlPort()
        log.info("Dry run: controlling a simulated MRC88, no hardware involved.")
    else:
        port = SerialPort(args.port)
    token_file = args.token_file or (None if args.dry_run else DEFAULT_TOKEN_FILE)
    token = load_token(token_file) if token_file else secrets.token_urlsafe(24)
    client = ControlClient(port)
    try:
        client.start()
        try:
            server = RemoteServer(client, names, token, args.listen, args.http_port)
        except OSError as exc:
            log.error("Error: can't serve on %s:%d: %s", args.listen, args.http_port, exc)
            return 1
        # A lost serial line stops the server, so a service manager can restart the whole thing.
        client.on_failure = lambda exc: threading.Thread(target=server.shutdown, daemon=True).start()
        log.info("Open %s on your phone (Ctrl-C to stop)", server.url(phone_host(args.listen)))
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            log.info("Stopped.")
        finally:
            server.server_close()
    finally:
        client.close()
    if client.failure is not None:
        log.error("Error: lost the serial line: %s", client.failure)
        return 1
    return 0


def do_warm(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    host.warm_upgrade(images["updater"], images["firmware"])
    return 0


def do_cold(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    host.cold_upgrade(images["booter"], images["loader"], images["firmware"])
    return 0


def do_verify(host: Mrc88Host, args: argparse.Namespace, images: dict[str, FdlFile]) -> int:
    firmware = images["firmware"]
    differences = host.verify_firmware(firmware)
    for difference in differences:
        log.error("page %d: %d byte(s) differ, the first at $%04X: %#04x in the file, %#04x in the unit",
                  difference.page, difference.count, difference.address, difference.expected, difference.found)
    if differences:
        log.error("The unit's firmware does NOT match %s.", firmware.path.name)
        return 1
    log.info("Match: all %d bytes of %s are in the unit's flash. The unit is restarting.",
             firmware.size, firmware.path.name)
    return 0


COMMANDS: dict[str, Callable[[Mrc88Host, argparse.Namespace, dict[str, FdlFile]], int]] = {
    "probe": do_probe,
    "whoami": do_whoami,
    "checksums": do_checksums,
    "control": do_control,
    "backup": do_backup,
    "upload": do_upload,
    "warm": do_warm,
    "cold": do_cold,
    "verify": do_verify,
}


def run(args: argparse.Namespace) -> int:
    if args.command == "simulate":
        backup = args.backup.read_bytes() if args.backup else None
        log.info("Simulated MRC88 listening on %s; tables go to %s", args.port, args.capture)
        serve(args.port, args.capture, SimulatedMrc88(backup=backup, end_session_on_sync=True))
        return 0
    if args.command == "show":
        log.info("%s", summarize(load_ddp(args.project)))
        return 0
    if args.command == "export":
        return do_export(args)
    if args.command == "apply":
        return do_apply(args)
    if args.command == "ui":
        return do_ui(args)
    if args.command == "remote":
        return do_remote(args)

    if args.command == "cold" and not args.dry_run and not args.confirmed_mrc88:
        log.error("Error: cold cannot check the unit type from bootstrap mode. If you are sure "
                  "this is a plain MRC88 or MRAUDIO8X8 (not an MRC88m), pass "
                  "--i-know-this-is-an-mrc88.")
        return 1
    images = load_images(args)
    device: SimulatedMrc88 | None = None
    if args.dry_run:
        device = SimulatedMrc88(mode="rom" if args.command == "cold" else "firmware")
        if args.command == "verify":
            device.load_program_flash(images["firmware"].segments)
        raw_port: Port = SimulatedPort(device)
        log.info("Dry run: talking to a simulated MRC88, no hardware involved.")
    else:
        raw_port = SerialPort(args.port)
        if args.command in FLASH_COMMANDS and not confirm_real_flash(args, images):
            log.info("Aborted; nothing was sent.")
            return 1
        if args.command == "verify" and not confirm_verify(args):
            log.info("Aborted; nothing was sent.")
            return 1

    host = Mrc88Host(LoggedPort(raw_port))
    try:
        status = COMMANDS[args.command](host, args, images)
    except ProtocolError:
        if not args.dry_run and host.flash_started:
            log.error(
                "Failed while flashing: the unit may not boot. Recover with a cold upgrade: "
                "python3 -m mrc88 cold --port %s (with the same firmware files)", args.port,
            )
        elif not args.dry_run and args.command in FLASH_COMMANDS:
            log.error("Failed before flashing started; the firmware in the unit is unchanged.")
        raise
    finally:
        raw_port.close()

    if args.command in FLASH_COMMANDS:
        if device is not None:
            verify_simulation(device, args, images)
        else:
            log.info("Firmware sent.")
            if args.command == "cold":
                log.info("Transfer your project to the unit again.")
    return status


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    configure_logging(getattr(args, "verbose", False), getattr(args, "transcript", None))
    try:
        return run(args)
    except (
        FirmwareFileError, ProtocolError, UnitTypeError, DdpError, BuildError, TableError, FileExistsError,
        ProjectFileError, FileNotFoundError, ControlError, RemoteConfigError,
    ) as exc:
        log.error("Error: %s", exc)
        return 1
