# Contributing

Thanks for helping. This project drives hardware that can be bricked by a bad firmware
upload, so correctness matters more than speed. The rules below are how every change is
judged, by people and by the automated review alike.

## Ways to help

- **Hardware reports.** If you own an MRC88, a
  [hardware report](https://github.com/timveil/open-mrc88/issues/new?template=hardware_report.yml)
  is the most valuable contribution there is, whether it worked or not.
- **Sample projects.** Dragon `.ddp` files that use features the builder refuses (paging,
  sense macros, a keypad page reached from two source buttons) let us confirm them against
  Dragon. Don't attach a project with personal data; open an issue first and we'll work out
  how to share it.
- **Code and docs.** Look for issues labelled `help wanted` or `good first issue`.

## Development

```sh
python3 -m unittest discover tests            # all must pass; they take a few seconds
uvx ruff check                                # lint (ruff.toml); add --fix for the safe fixes
python3 -m mrc88 <command> --dry-run          # any device command against the simulator
python3 tools/re/comparetables.py PROJECT.ddp TABLE_DIR   # builder vs. Dragon's tables
```

Running the tools needs nothing but Python 3.11 or later. The one dev tool is
[ruff](https://docs.astral.sh/ruff/), a single binary with no Python dependencies; `uvx`
runs it without installing anything (or `pipx run ruff check`). Reverse-engineering setup
(Ghidra, the Dragon harness) is in [docs/development.md](docs/development.md).

## Project rules

These are specific to this codebase and are not negotiable.

1. **Standard library only.** No runtime or test dependencies. Serial I/O is raw `termios`
   (`mrc88/ports.py`), not pyserial. If you think a dependency is worth it, open an issue
   first and explain what it pulls in and why the stdlib can't do it.
2. **Never touch a real serial port in tests or examples.** Use `--dry-run`, the simulator or
   a pty. `warm` and `cold` write flash, `cold` wipes the unit's project, and `upload` replaces it.
3. **Match Dragon byte for byte.** `mrc88/build.py` follows `CDEPrjBuilderMrc88`. Record
   order and de-duplication decide every reference offset, so a change that "looks
   equivalent" usually isn't. Check every builder change with `comparetables.py` on both
   sample projects, not only the unit tests.
4. **Refuse, don't guess.** A project feature or device response not yet confirmed raises
   `BuildError` (or `DdpError`, `TableError`, `ProtocolError`) with a message naming the
   feature. Never emit plausible-looking bytes.
5. **Label evidence.** The docs mark claims **[code]** (decompiled host code), **[fw]** (HC11
   disassembly), **[manual]** (Xantech's own manuals), **[unit]** (seen on a real unit) or **[inferred]**. Keep the markers accurate, and update the doc in the same PR
   that confirms or corrects a format.
6. **No vendor files.** Xantech firmware, installers, DLLs, manuals and `.ddp` samples stay out
   of the repo (`work/` is gitignored). Treat them as untrusted input: run Python that reads them with
   `python3 -I`.

## Code conventions

General Python practice, written down so that review is consistent. Where existing code
departs from one of these, match the surrounding file and don't reformat code you aren't
otherwise changing.

### Style

- Follow [PEP 8](https://peps.python.org/pep-0008/). Keep lines under 100 characters where
  practical; ruff enforces 120. `ruff.toml` enforces what can be checked mechanically
  (unused names, bare excepts, leftover prints, module docstrings, likely bugs); the rest
  is for review.
- `from __future__ import annotations` at the top of every module.
- f-strings for formatting, `pathlib.Path` for paths.
- Names say what a thing is (`zones`, `macro`, `offset`), not its type (`zone_list`). Constants
  are `UPPER_CASE`; private helpers start with `_`.

### Types and data

- Type hints on every public function, method and dataclass field
  ([PEP 484](https://peps.python.org/pep-0484/)). Use `X | None`, not `Optional[X]`.
- Prefer frozen `@dataclass`es for values. Records compare by value because Dragon
  de-duplicates by value.
- Bytes are `bytes`, built with `bytearray` and frozen at the end. Multi-byte values are
  big-endian unless a format says otherwise; write it as `int.to_bytes(n, "big")`.

### Don't repeat yourself

- Every magic number gets a named constant with a comment giving its source (the Dragon
  function, firmware address or doc section). Table offsets, command codes and limits are
  defined once and imported where needed.
- Don't copy-paste a loop to handle a second port, zone or table. Parameterize the one
  you have.
- A shared format belongs in one place: framing and CRC in `host.py`/`crc.py`, table headers
  in `tables.py`, record layouts in `records.py`. Don't re-implement one inline.
- Docs and code shouldn't restate each other at length. The doc explains the format and the
  evidence; the code links to it by name.

### Functions and errors

- Small functions that each do one thing. If a function needs a comment to say *what* it
  does, it needs a better name or splitting.
- Guard clauses over nested conditionals.
- Fail loudly. Raise the project's own exceptions (`mrc88/errors.py`, `BuildError`,
  `DdpError`, `TableError`) with a message that says what was found and what was expected.
- No bare `except:` and no `except Exception` unless the handler re-raises. Catch the
  specific exception you can handle.
- No `print` debugging in finished code; the CLI uses `logging`.

### Documentation

- Every module has a docstring saying what it covers
  ([PEP 257](https://peps.python.org/pep-0257/)). Public classes and non-obvious functions do too.
- In ported code, the docstring names the Dragon function or firmware routine it follows
  (`"""CDEPrjBuilderMrc88::BuildTier2Table for one zone. ..."""`), so a reviewer can check it
  against the decompile.
- Comments explain *why*: a quirk of Dragon, an evidence source, a reason something is
  refused. Don't comment what the code already says.
- User-facing behaviour changes update `README.md`; format discoveries update `docs/`.

### Tests

- Every behaviour change comes with a test, in `tests/test_mrc88.py` with `unittest`.
- Expected bytes are written out (hex strings with a comment on where they come from), not
  computed by the code under test.
- Every refusal gets a test that it fires, and fires for the stated reason.
- Tests are fast, deterministic and offline: no network, no real serial ports, no sleeps
  beyond what the simulator needs.

### Security

- Treat `.ddp`, `.fdl`, backups and anything read from the device as untrusted input. Check
  lengths and ranges before indexing; never `eval`, `pickle` or `shell=True` on them.
- Read backups only through `recovery.py`, which strips paths from zip members, caps their
  size and never overwrites an existing file.

## Pull requests

- Branch from `main`; one topic per PR. Keep unrelated refactors out.
- Commit subjects: imperative mood, lowercase, no trailing period, under 72 characters
  (`refuse units that don't report as an mrc88`). Add a body when the *why* isn't obvious
  from the diff.
- Fill in the PR template's checklist. CI runs ruff, then the tests on Linux and macOS for
  each supported Python, and GitHub Copilot reviews every PR against these rules. Address or
  answer each review comment before merging; a human approves the merge.
- Never force-push a branch someone else has reviewed; add commits instead.
