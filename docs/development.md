# Development setup

What you need to work on this repo, from "run the tests" up to "decompile Dragon and capture
its reference tables". Each level only needs the ones above it.

| Level | For | Needs |
|---|---|---|
| 1. Code | tests, lint, the CLI, the simulator | Python 3.11+, `uv` (or `pipx`) for ruff |
| 2. Reference data | `comparetables.py`, builder work | the sample projects and Dragon's tables in `work/` |
| 3. Dragon harness | capturing new reference tables | Docker on an arm64 host, the Dragon installer, .NET 2.0 SP2 |
| 4. Reverse engineering | decompiling Dragon, disassembling firmware | Ghidra 12.2 + JDK 21 or later, Homebrew `binutils`, `p7zip` |

Nothing in levels 2-4 is in git. Xantech's and Microsoft's files can't be redistributed, so
`work/` and the Docker volume are gitignored and local to each machine. To move to a new
machine, either copy them ([below](#moving-to-another-machine)) or rebuild them from the
original downloads.

## 1. Code

```sh
git clone https://github.com/timveil/open-mrc88.git && cd open-mrc88
python3 -m unittest discover tests     # all must pass
uvx ruff check                         # lint; config in ruff.toml (or: pipx run ruff check)
python3 -m mrc88 whoami --dry-run      # any device command against the simulator
```

There's nothing to install for the package itself. `uv` comes from `brew install uv` or
<https://docs.astral.sh/uv/>.

## 2. Reference data (`work/samples`)

```
work/samples/projects/Xantech_MRC88.ddp          Xantech's sample project ("sample")
work/samples/projects/MRC88Project.ddp           a second sample ("mrc88project")
work/samples/dragon-tables/sample/*.tbl*         Dragon's compiled tables for each,
work/samples/dragon-tables/mrc88project/*.tbl*   captured with the harness (level 3)
work/firmware/                                   the four files README.md lists under "Firmware files"
```

The `.ddp` samples ship with Universal Dragon; the tables come from level 3. With them:

```sh
python3 -I tools/re/comparetables.py work/samples/projects/Xantech_MRC88.ddp work/samples/dragon-tables/sample
python3 -I tools/re/comparetables.py work/samples/projects/MRC88Project.ddp work/samples/dragon-tables/mrc88project
```

Every table should say `match`. Run both after any change to `mrc88/build.py`,
`records.py` or `tables.py`.

## 3. Dragon harness (`tools/harness`)

Runs Universal Dragon 2.3.36 under Wine in an arm64 Linux container, so Dragon can compile a
project and write its tables to disk. It needs an **arm64 host** (Apple silicon with OrbStack
or Docker Desktop, or arm64 Linux): the image is built on Hangover's arm64 packages, and FEX
and QEMU don't work. Background is in
[mrc88-project-transfer.md](mrc88-project-transfer.md#reference-tables).

**2.3.39 beta.** Xantech also lists Universal Dragon 2.3.39 as a beta (`setup_full_2.3.39.0.exe`,
built 2010-12-16). Its `ProjectMrc88.dll` differs from 2.3.36's (about 1 KB more code), and so do
`ProjectMrc.dll`, `Base.dll`, `OS.dll` and `Transfer.dll`; it adds MX88 and MRC88m 3.x support.
Installed the same way in a second prefix, it compiles the two samples, the unit's own project
and ten edited test projects into tables byte-identical to 2.3.36's. So this project stays on
2.3.36. Unlike 2.3.36, 2.3.39 writes its debug tables to a `Debug` subfolder of its program
folder; `capture-tables.sh` looks in both places. `Transfer.dll`'s changes were not diffed
function by function. Its new strings are MX88 (`CDEXferMX88`) plus one error message in
`CDEPrjXferMrc::TransferProject`, so the MRC88 upload may have changed; our uploads follow
2.3.36 and have worked on a real unit.

### Inputs

| Variable | Contents | Where it comes from |
|---|---|---|
| `$LAYOUT` (`work/dragon/layout`) | Dragon's files as the MSI would install them | unpacked from the installer, below |
| `$PREREQ` (`work/dragon/prereq/files`) | the prerequisites MSI's files (for the VC90 9.0.21022.8 runtime) | unpacked from the installer, below |
| `$NET` (`work/dragon/dotnet`) | `NetFx20SP2_x64.exe` | Microsoft's .NET Framework 2.0 SP2 download; `setup-prefix.sh` gives its SHA-256 |

### Unpacking the installer

Download Universal Dragon 2.3.36 (Full Version) from <https://xantech.com/downloads>: a zip
holding `setup_full_2.3.36.0.exe`. Treat everything in it as untrusted: keep it in `work/`, and
run the scripts with `python3 -I`.

```sh
brew install p7zip
W=work/dragon
python3 -I tools/re/isx.py setup_full_2.3.36.0.exe "$W/installer"   # InstallShield overlay -> MSIs
# Main MSI: table streams and cabinet, then lay the files out by install path.
7z x -y -o"$W/msi" "$W/installer/Universal Dragon.msi"
7z x -y -o"$W/msi/files" "$W/msi"/*.cab
python3 -I tools/re/msilayout.py "$W/msi" "$W/msi/files" "$W/layout"
# The firmware files, for --firmware-dir and the vendor-image test.
D="$W/layout/ProgramFilesFolder/Xantech/Universal Dragon v2.3/Firmware"
mkdir -p work/firmware && cp "$D/MRC88/mrc88_v227.fdl" "$D/MRC/Bootstrap"/mrc88*.bin work/firmware/
# Only for the harness. Prerequisites MSI: its table streams go to prereq/raw and its files to prereq/files.
7z x -y -o"$W/prereq/raw" "$W/installer/"*"Prerequisites.msi"
7z x -y -o"$W/prereq/files" "$W/prereq/raw"/*.cab
```

`tools/re/msifiles.py TABLES_DIR EXTRACTED_DIR` lists which File-table keys are the firmware
images, if you need to find them again. Check the result against the inputs table: `layout/`
should hold `ProgramFilesFolder/Xantech/Universal Dragon v2.3/UD.exe`.

### Building and running

```sh
export LAYOUT=$PWD/work/dragon/layout PREREQ=$PWD/work/dragon/prereq/files NET=$PWD/work/dragon/dotnet
docker build -t mrc88-dragon-harness tools/harness
docker run --rm -v mrc88-wine:/wine -v "$NET":/dotnet:ro mrc88-dragon-harness setup-prefix.sh     # slow: installs .NET
docker run --rm -v mrc88-wine:/wine -v "$LAYOUT":/dragon:ro -v "$PREREQ":/prereq:ro \
  mrc88-dragon-harness install-dragon.sh
# Capture: PROJECTS holds the .ddp files, OUT receives the tables.
docker run --rm -v mrc88-wine:/wine -v "$PWD/work/samples/projects":/projects:ro \
  -v "$PWD/work/samples/dragon-tables":/work mrc88-dragon-harness capture-tables.sh Xantech_MRC88.ddp /work/sample
```

The prepared Wine prefix lives in the Docker volume `mrc88-wine`, so the first two `docker run`s
only happen once per machine. Dragon's dialogs never paint under Wine; drive it from the
command line as above. `run-dragon.sh` starts the GUI with COM1 wired to
`python3 -m mrc88 simulate` instead.

## 4. Reverse engineering

### Ghidra (decompiling Dragon)

1. Install a JDK 21 or later (e.g. `brew install --cask temurin`).
2. Download Ghidra 12.2 from <https://github.com/NationalSecurityAgency/ghidra/releases>, check
   its SHA-256 against the release notes, and unzip it to `work/ghidra/dist/`. (Homebrew's cask
   works too, but keeping it in `work/` pins the version.)
3. **Apple silicon only:** the release has no macOS arm64 decompiler, and decompiles fail with an
   empty error until you build it. This needs the Xcode command-line tools:

   ```sh
   cd work/ghidra/dist/ghidra_12.2_PUBLIC/support/gradle && ./gradlew buildNatives
   ```

   Run it from `support/gradle`, not the install root. It produces
   `Ghidra/Features/Decompiler/build/os/mac_arm_64/decompile`.
4. Import the Dragon DLLs from `$LAYOUT/ProgramFilesFolder/Xantech/Universal Dragon v2.3/`
   (the device logic is in `ProjectMrc88.dll`, `ProjectMrc.dll`, `Project.dll` and `Base.dll`)
   into a project at `work/ghidra/project/xantech.gpr`, and let auto-analysis run once.

Headless use, with the scripts in `tools/re`:

```sh
G=work/ghidra/dist/ghidra_12.2_PUBLIC/support/analyzeHeadless
D="$LAYOUT/ProgramFilesFolder/Xantech/Universal Dragon v2.3"
$G work/ghidra/project xantech -import "$D/ProjectMrc88.dll"              # once per DLL
$G work/ghidra/project xantech -process ProjectMrc88.dll -noanalysis -readOnly \
  -scriptPath tools/re -postScript DumpMatching.java 'BuildTier2' OUTDIR  # decompile matching functions
```

`DumpVtables.java` finds unexported methods through vtables (record slot +0x0c is
`BuildTable`, table slot +0x10 is `CreateRecord`), and `DumpAddrs.java` decompiles by address.
`-process` takes the name the DLL was imported under. Dragon's C++ symbols are intact, so
`DumpMatching.java` takes a regex over demangled names such as `CDEPrjBuilderMrc88::BuildTier2Table`.

### HC11 firmware

Stock Ghidra has no 68HC11 processor module. The boot loader, loader, updater and firmware
were disassembled with GNU binutils instead:

```sh
brew install binutils
"$(brew --prefix binutils)/bin/objdump" -D -b binary -m m68hc11 work/firmware/mrc88loader.bin
```

`.fdl` images are a segment table of (page, address, length, offset) over 8 banked 32 KB
pages; `mrc88/fdl.py` reads them, so dump a segment's bytes from Python before disassembling.

## Moving to another machine

Copying is faster than rebuilding. On the old machine:

```sh
# Everything local in one archive (~1.5 GB; leave out work/ghidra/dist to save ~1 GB and re-download it).
tar czf mrc88-work.tgz work/
# The prepared Wine prefix, if you'll capture tables on the new machine.
docker run --rm -v mrc88-wine:/wine -v "$PWD":/out debian:trixie tar czf /out/mrc88-wine.tgz -C /wine .
```

On the new machine, after cloning:

```sh
tar xzf mrc88-work.tgz
docker volume create mrc88-wine
docker run --rm -v mrc88-wine:/wine -v "$PWD":/in debian:trixie tar xzf /in/mrc88-wine.tgz -C /wine
docker build -t mrc88-dragon-harness tools/harness
```

Then redo step 3 of the Ghidra setup on Apple silicon (the native decompiler is built per
machine), and check with `comparetables.py` on both samples. Keep the archives private: they
hold Xantech's and Microsoft's software.
