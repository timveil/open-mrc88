# CLAUDE.md

Mac/Linux replacement for Xantech's Universal Dragon (Windows) for the MRC88 controller:
firmware upgrade, backup, and compiling and uploading keypad projects over RS-232. See
README.md for commands and status.

## Commands

- Tests: `python3 -m unittest discover tests` (all must pass; they run in a few seconds).
- Lint: `uvx ruff check` (config in `ruff.toml`; must be clean).
- CLI: `python3 -m mrc88 <command> --dry-run` exercises any device command against the simulator.
- Table check against Dragon: `python3 tools/re/comparetables.py PROJECT.ddp TABLE_DIR`.

## Rules

- **Standard library only.** Serial is raw `termios` (`mrc88/ports.py`); no pyserial.
- **Never talk to a real serial port** unless the user asks. Use `--dry-run`, the simulator,
  or a pty. `warm` and `cold` write flash; `cold` wipes the unit's project; `upload` replaces it;
  `verify` runs our own code on the unit.
- **Match Dragon byte for byte.** `mrc88/build.py` follows `CDEPrjBuilderMrc88` in
  `projectmrc88.dll`. Record order and dedupe decide every reference offset, so a change
  that "looks equivalent" usually is not. Check every builder change with
  `comparetables.py` on both sample projects, not just the unit tests.
- **Refuse, don't guess.** A project feature not yet confirmed against Dragon raises
  `BuildError` (or `DdpError`, `TableError`) instead of emitting plausible bytes.
- **Label evidence in docs.** The docs mark claims **[code]** (decompiled host code),
  **[fw]** (HC11 disassembly), **[manual]** (Xantech's manuals), **[unit]** (seen on a real
  unit) or **[inferred]**. Keep the markers accurate, and update the
  doc when a format is confirmed or corrected.
- Vendor files (firmware, installer, MSIs, DLLs, `.ddp` samples) are untrusted input: keep them out of
  the repo, and run Python that reads them with `python3 -I`.

## Conventions

Follow the code conventions in CONTRIBUTING.md (DRY, named constants with their source,
type hints, docstrings naming the ported Dragon function, specific exceptions, a test for
every behaviour change). `.github/copilot-instructions.md` holds the same rules for
Copilot's PR review; keep the two in step.

## Code map

- `host.py`: the protocol (handshake, chunked transfer with CRC-16 and ACK/NAK, sequences).
- `simulator.py`, `sim_server.py`: device side, for dry runs, tests and the Wine harness.
- `fdl.py`, `checksum.py`, `recovery.py`, `crc.py`: firmware files, checksums, the backup format.
- `flashreader.py`: the HC11 program `verify` loads (source in `tools/hc11`); `tests/hc11.py` emulates it.
- `ddp.py`: Dragon `.ddp` project XML → dataclasses, and `write_ddp` (saves XML as Dragon does).
- `projectfile.py`: the editable `project.toml` (`export`, `apply`), applied onto the base `.ddp`.
- `ui.py`, `static/`: `mrc88 ui`, the browser editor for a `project.toml` (127.0.0.1 only, token-gated API).
- `tables.py`: table framework (headers, refs as byte offsets, dedupe, wire IDs).
- `records.py`: one class per record type. `icons.py`: icon PNGs → LCD bitmaps. `build.py`: project → tables.

## Open work

Tracked as issues in the GitHub repo (`gh issue list`). Start there.
`warm` and `cold` have not been tried on real hardware.

## Local working files (`work/`, gitignored)

How to recreate or copy all of this on a new machine is in `docs/development.md`.

- `work/samples/projects/*.ddp`: the two sample projects (`Xantech_MRC88.ddp`, `MRC88Project.ddp`).
- `work/samples/dragon-tables/{sample,mrc88project}`: Dragon's tables for them, the reference
  for `comparetables.py`.
- `work/firmware/`: Xantech's MRC88 images and helper files, for `--firmware-dir` and the
  vendor-image test (skipped when missing).
- `work/dragon/`: the original installer MSIs (including Graphics v1.2), the unpacked files
  (`layout`, the harness's `$LAYOUT`), prerequisites (`prereq/files`, `$PREREQ`), and the .NET
  2.0 SP2 installer (`dotnet`, `$NET`). Dragon's bundled manuals are in
  `layout/ProgramFilesFolder/Xantech/Universal Dragon v2.3/Help/`.
- `work/ghidra/project/xantech.gpr`: the Ghidra project. `work/analysis/`: decompile dumps,
  HC11 disassembly, scratch scripts.

## Reverse-engineering setup

- Dragon reference tables come from the Docker image in `tools/harness` (arm64, Hangover +
  box64, real .NET 2.0 SP2; FEX and QEMU do not work). The prepared Wine prefix lives in the
  Docker volume `mrc88-wine`. Steps are in `docs/mrc88-project-transfer.md` under
  "Reference tables". Dragon's dialogs never paint under Wine, so drive it from the command line.
- Ghidra scripts are in `tools/re/*.java`.
