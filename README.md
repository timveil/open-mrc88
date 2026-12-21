# open-mrc88

Program Xantech MRC88 controllers from macOS and Linux.

[![ci](https://github.com/timveil/open-mrc88/actions/workflows/ci.yml/badge.svg)](https://github.com/timveil/open-mrc88/actions/workflows/ci.yml)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](#requirements)
[![dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen.svg)](#requirements)
[![hardware: one unit](https://img.shields.io/badge/hardware-tested%20on%20one%20unit-yellow.svg)](#what-works)

Mac and Linux tools for the **Xantech MRC88**, a whole-house audio/video controller from
the 2000s. They do what Xantech's Windows-only software does: flash firmware, back up the
unit, and compile and upload keypad projects over the MRC88's serial programming port. They
also add two things Xantech never had: a browser editor for projects and a phone remote.
There's nothing to install and no Windows machine needed.

> [!WARNING]
> Everything here was reverse-engineered and has been tested on **one real unit**
> (firmware 2.27): who-am-I, backup, checksums, project uploads, firmware read-back and the phone
> remote worked there, but **firmware upgrades have not been tried on real hardware**. A failed
> firmware upgrade can leave the controller in bootstrap mode. Take a backup first, read
> [First connection](#first-connection), and use it at your own risk. This project is not
> affiliated with, endorsed by, or supported by Xantech or its owners.

Plain MRC88 and MRAUDIO8X8 only. `warm` runs who-am-I first and refuses any unit that reports
anything else; `cold` can't check (bootstrap mode has no who-am-I), so on a real port it
requires `--i-know-this-is-an-mrc88`. Xantech's firmware is not included: see
[Firmware files](#firmware-files).

## The MRC88

The MRC88 is an eight-source, eight-zone audio/video distribution amplifier and controller.
One rack unit sends any of eight sources (tuners, CD changers, media servers) to eight rooms,
and each room has its own LCD wall keypad and IR emitters. Rooms 1-6 have a built-in amplifier
channel; every room has a preamp output for an external one. The keypads are
programmable: every button runs a macro of amplifier commands, IR codes and RS-232 strings, so
pressing "CD" in the kitchen can switch the source, power the player on and start it playing.
Installers set all of this up in a Windows program and upload it to the unit as a project.

| Model | Notes | Supported here |
|---|---|---|
| MRC88 | the original | yes |
| MRAUDIO8X8 | audio-only sibling; same firmware, reports its own unit type | yes |
| MRC88m | later redesign with different firmware ("MRC88m firmware cannot be used with a regular MRC88") | no |

<p align="center">
  <img src="docs/images/mrc88-rear.svg" alt="MRC88 rear panel connectors: sources, zone outputs, IR and RS-232" width="800">
  <br>
  <img src="docs/images/mrc88-front.svg" alt="MRC88 front panel connectors behind the access door" width="500">
</p>

Simplified diagrams drawn for this project; [docs/hardware.md](docs/hardware.md) says what each
connector does.

## History

- **Xantech** was founded in 1969 and built its name on IR repeaters and A/V distribution, from
  a campus in Sylmar, California. In 2000 Linear Corp., part of Nortek, bought the company
  ([Security Sales](https://www.securitysales.com/news/linear-bolsters-its-home-controls-offerings-through-acquisition-of-xantech/)),
  and by 2010 it sat in Nortek's AVC Group
  ([press release](https://clynemedia.com/Xantech/NewRepsFall10/XantechComm_NewRepsFall10.html)).
- **The MRC88** followed the four-zone MRC44
  ([Residential Systems](https://www.residentialsystems.com/archive/xantech-debuts-multiroom-control-solution)).
  Its earliest manual is dated 2003, which calls it the next generation of Xantech's "WAVE"
  whole-house system. The MRC88m later replaced it.
- **The software.** Early units were programmed with *Dragon Drop-IR* (DragMRC) on Windows 98
  to XP. *Universal Dragon* replaced it, for Windows XP, Vista and 7
  ([Xantech FAQ](https://xantech.com/node/2090)). The last MRC88 firmware, v2.27, dates from 2008.

Plenty of these units are still in walls and racks. Programming them takes a Windows PC with
a serial port, .NET 2.0 and a 2000s-era Windows install, and those are getting harder to find. This project keeps
the units programmable from a current Mac or Linux machine.

## What works

| Area | State |
|---|---|
| Who-am-I, checksums, backup | implemented; tested on a real unit (firmware 2.27) |
| Firmware upgrade (warm and cold) | implemented; tested against the simulator only |
| Firmware read-back (`verify`) | implemented; tested on a real unit (firmware 2.27) |
| Reading Dragon `.ddp` project files | implemented |
| Compiling a project to MRC88 tables | matches Dragon byte for byte on the sample projects, a real unit's project and test projects for each newer feature; features not yet confirmed are refused |
| Uploading a project | implemented, with the backup copy Dragon stores and a checksum check afterwards; tested on a real unit |
| Editing a project in the browser (`ui`) or as text (`export`, `apply`) | implemented; Dragon opens and compiles the result |
| Phone remote through the rear COM PORT (`remote`) | implemented; tested on a real unit |

Open work is tracked in [issues](https://github.com/timveil/open-mrc88/issues).

## In the browser

**Project editor** (`mrc88 ui`). Export the project from the unit or a Dragon `.ddp`, then edit
what each keypad button does on press and hold, the commands they run, zone names and links,
and the source icons on the keypads' LCD. Upload the result when you're done. It runs on your
own computer and only answers on 127.0.0.1. See [docs/project-format.md](docs/project-format.md).

<p align="center">
  <img src="docs/images/editor-keypad.png" alt="The project editor's Keypad tab: a keypad drawn with its source icons, the zone's pages on the left, and the selected POWER key's press and hold commands on the right" width="800">
</p>

| Commands | Zones and links | Icons |
|---|---|---|
| <img src="docs/images/editor-commands.png" alt="The Commands tab: every command the buttons use, with its type, route, outputs, values and how many buttons use it" width="260"> | <img src="docs/images/editor-zones.png" alt="The Zones and links tab: each zone's name, preamp mode and IR loopback, and the linked zones" width="260"> | <img src="docs/images/editor-icons.png" alt="The Icons tab: the source icons, and a pixel grid for drawing the selected one" width="260"> |

It follows the system's dark mode:

<p align="center">
  <img src="docs/images/editor-keypad-dark.png" alt="The project editor's Keypad tab in dark mode" width="800">
</p>

**Phone remote** (`mrc88 remote`). Power, source, volume, tone and mute for every zone, plus
all off, with the keypads' own source icons. It runs on a small computer wired to the rear COM
PORT, such as a Raspberry Pi, and phones on the home network open it. See
[docs/remote.md](docs/remote.md).

<p align="center">
  <img src="docs/images/phone-remote.png" alt="The phone remote: a card per zone with power, source icons, a volume slider, mute and tone controls" width="300">
  <img src="docs/images/phone-remote-dark.png" alt="The phone remote in dark mode" width="300">
</p>

The screenshots show a demo project; the remote is running against the built-in simulator
(`--dry-run`).
`python3 tools/screenshots.py docs/images` retakes them all (it needs Chrome).

## Requirements

- Python 3.11 or later, standard library only. Serial access uses POSIX `termios`, so
  macOS and Linux work and Windows does not.
- A cable to one of the MRC88's front-panel programming ports:

  | Port (front panel) | Cable | Notes |
  |---|---|---|
  | **USB COM** (USB Type-B, later units) | USB A-to-B ("printer") cable | An FTDI chip with stock IDs, so macOS needs no driver. Plugging it in overrides the front DB9. |
  | **RS232 COM** (DB9) | Straight-through DB9 male-to-female cable (Xantech shipped one, P/N 05913410), plus a USB-to-RS-232 adapter (FTDI recommended) if the computer has no serial port | Not a null-modem cable. Use this port for a `cold` upgrade: whether that works over USB is unconfirmed. |

  Either way the port appears as `/dev/cu.usbserial-*` on macOS or `/dev/ttyUSB*` on Linux.
  Unplug the cable before power-cycling the MRC88: a unit once came up without its green
  lights, with keypads stuck on their version screen, after restarting with USB attached.

  The **COM PORT** (DB9) on the back is not a programming port. It takes the RS-232 control
  protocol used by automation systems, through the same kind of straight-through cable: Xantech
  wired it so a PC connects without a null modem.

## Usage

```sh
git clone https://github.com/timveil/open-mrc88.git && cd open-mrc88
python3 -m mrc88 --help
python3 -m mrc88 show MyProject.ddp            # summarize a Dragon project
python3 -m mrc88 export MyProject.ddp --out my-project   # editable settings, see docs/project-format.md
python3 -m mrc88 whoami --dry-run              # any device command, against the built-in simulator
python3 -m mrc88 whoami --port /dev/cu.usbserial-XXXX
```

Device commands take `--port DEVICE` or `--dry-run`, plus `-v` and `--transcript FILE` for a
byte-level wire log.

| Command | What it does |
|---|---|
| `probe` | Handshake, then disconnect |
| `whoami` | Unit type, firmware and keypad versions |
| `checksums [--backup FILE]` | Project and backup checksums; with `--backup`, compares them with a backup file |
| `control MESSAGE...` | Send [control-protocol](docs/mrc88-control-protocol.md) messages such as `'!1PR1+'` or `'?1VO+'` over the programming port and print the replies. Only queries have been tried on a unit; audio stops while the session is open |
| `remote (--port DEV \| --dry-run) [--names TOML] [--project PROJECT]` | Serve a phone page that controls every zone through the rear COM PORT: see [docs/remote.md](docs/remote.md) |
| `backup [--out FILE]` | Download the project backup stored in the unit (a zip holding the `.ddp`) |
| `warm --firmware-dir DIR [--firmware FDL] [--yes]` | Upgrade a working unit, keeping its project. Refuses anything but an MRC88/MRAUDIO8X8 |
| `cold --firmware-dir DIR [--firmware FDL] [--yes] [--i-know-this-is-an-mrc88]` | Recovery upgrade from bootstrap mode. **Wipes the project**. The flag is required with `--port` |
| `verify --firmware-dir DIR [--firmware FDL] [--yes]` | Read the unit's firmware back (about 4 minutes) and compare it with a firmware file. Never writes the firmware, but the unit restarts afterwards; take a backup first. Only for units running v2.27 |
| `upload PROJECT [--yes]` | Compile a `.ddp` (or apply a `project.toml` first), send it and its backup copy, then compare the unit's checksums. Replaces the unit's project |
| `simulate --port PTY --capture DIR` | Act as an MRC88 on a serial device and save what the host sends |
| `show PROJECT` | Summarize a `.ddp` file |
| `export PROJECT --out DIR` | Write a `.ddp`'s editable settings as `DIR/project.toml`, with its source icons as PNGs |
| `apply TOML --out FILE` | Apply a `project.toml` to its base `.ddp` and write the result |
| `ui TOML [--http-port N] [--no-browser] [--port DEV \| --dry-run]` | Edit a `project.toml` in the browser: button press and hold lists, commands, zones and links, source icons. With `--port` (or `--dry-run`), its Upload sends the saved project to the unit |

### Firmware files

Only `warm`, `cold` and `verify` need these. The firmware is Xantech's copyrighted work, so it isn't in
this repo. Xantech's [downloads page](https://xantech.com/downloads) has no separate firmware
download, but the Universal Dragon 2.3.36 full installer contains every file needed:

- From a Windows machine with Universal Dragon 2.3.36 installed, copy the `Firmware` folder from
  `Program Files (x86)\Xantech\Universal Dragon v2.3` (`Program Files` on 32-bit Windows).
- Without Windows, [unpack the installer](docs/development.md#unpacking-the-installer).

Pass that folder as `--firmware-dir`. The commands use these files from it, and on a real port
refuse any whose SHA-256 isn't a known Xantech file's:

| File | Used by |
|---|---|
| `MRC88/mrc88_v227.fdl` | `warm`, `cold`, `verify` |
| `MRC/Bootstrap/mrc88updater.bin` | `warm` |
| `MRC/Bootstrap/mrc88bootload.bin`, `mrc88loader.bin` | `cold` |

With `--dry-run` and no files, they send synthetic images to the simulator.

### First connection

```sh
P=/dev/cu.usbserial-XXXX
python3 -m mrc88 probe --port "$P"
python3 -m mrc88 whoami --port "$P"          # stop unless it reports an MRC88
python3 -m mrc88 backup --port "$P" --out recovery.bin
python3 -m mrc88 checksums --port "$P" --backup recovery.bin
```

Only after that, `warm --firmware-dir DIR`, then `checksums` again to confirm the project survived. The newest
MRC88 firmware Xantech published is v2.27 (2008). Keypad firmware can't be updated (Dragon
can't either); `whoami` only reports it.

If you try this on real hardware, please
[report how it went](https://github.com/timveil/open-mrc88/issues/new?template=hardware_report.yml),
whether it worked or not.

## How it was built

Xantech never documented the wire protocol. The protocol and table formats were recovered
from Universal Dragon 2.3.36 (decompiled with Ghidra) and from a disassembly of the MRC88's
HC11 boot loader and firmware. Every claim in the docs is marked with its evidence:
**[code]** (decompiled host code), **[fw]** (firmware disassembly), **[manual]** (Xantech's
manuals), **[unit]** (seen on a real unit) or **[inferred]**.

The project compiler is checked against Dragon itself. `tools/harness` runs Universal Dragon
under Wine in an arm64 Linux container, where it writes every compiled table to disk, and
`tools/re/comparetables.py` diffs those tables against ours. Features that no reference
project exercises are refused with an error, not guessed at.

- [docs/mrc88-firmware-protocol.md](docs/mrc88-firmware-protocol.md): handshake, firmware
  upload, recovery, who-am-I, checksums.
- [docs/mrc88-project-transfer.md](docs/mrc88-project-transfer.md): project upload sequence,
  table formats, build order, and the reference-table harness.
- [docs/remote.md](docs/remote.md): controlling the zones from a phone, with a Raspberry Pi on
  the COM PORT.
- [docs/mrc88-control-protocol.md](docs/mrc88-control-protocol.md): the RS-232 text protocol
  automation systems use on the rear COM PORT, including unsolicited status reports.
- [docs/development.md](docs/development.md): setting up a machine to work on this, from running
  the tests to Ghidra and the Dragon harness, and moving that setup to another machine.
- [docs/project-format.md](docs/project-format.md): the editable `project.toml` that `export`,
  `apply`, `upload` and `ui` use.
- [docs/hardware.md](docs/hardware.md): diagrams of the MRC88's connectors and of the keypad,
  what each part is for, and what is known about keypad firmware.

## Layout

```
mrc88/            the package: CLI, protocol host, simulator, .ddp reader, table builder
tests/            unit tests (python3 -m unittest discover tests)
docs/             protocol and table-format notes, with evidence markers
tools/re/         reverse-engineering scripts (Ghidra exports, installer unpacking, table comparison)
tools/hc11/       source of the RAM program `verify` runs on the unit
tools/screenshots.py  retakes the README's screenshots of the editor and the remote
tools/harness/    arm64 Docker image that runs Dragon under Wine to capture reference tables
```

## More about the MRC88

- [MRC88 installation manual](https://www.manualslib.com/manual/338968/Xantech-Mrc88.html) (ManualsLib)
- [Xantech FAQ on legacy products](https://xantech.com/node/2090)
- [hass-xantech](https://github.com/rsnodgrass/hass-xantech): Home Assistant control of
  Xantech amplifiers over RS-232. Use it if you run Home Assistant; this project's phone
  remote works on its own, and this project also covers programming and firmware.

## Contributing

Bug reports, hardware reports and pull requests are welcome. See
[CONTRIBUTING.md](CONTRIBUTING.md) for the code conventions and how changes are checked.

## License

[MIT](LICENSE). Xantech, MRC88, Dragon Drop-IR and Universal Dragon are trademarks of their
respective owners and are used here only to describe compatibility.
