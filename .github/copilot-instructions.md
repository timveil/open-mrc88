# Review instructions for this repository

Mac/Linux replacement for Xantech's Universal Dragon (Windows) for the MRC88 controller:
firmware upgrade, backup, and compiling and uploading keypad projects over RS-232. A wrong
byte can brick a unit, so review for correctness first. The full rules are in
CONTRIBUTING.md; these are the ones to check on every pull request.

## Flag as blocking

- Any new import outside the Python standard library, or pyserial. Serial I/O is raw
  `termios` in `mrc88/ports.py`.
- Tests or examples that open a real serial device. They must use `--dry-run`, the
  simulator (`mrc88/simulator.py`) or a pty.
- Builder code (`mrc88/build.py`, `records.py`, `tables.py`) that emits bytes for a project
  feature without evidence from Dragon. Unconfirmed features must raise `BuildError`,
  `DdpError` or `TableError`. Ask whether `tools/re/comparetables.py` was run on both
  sample projects.
- Reordered record creation or changed de-duplication in the builder: record order sets
  every reference offset, so "equivalent" refactors change the output.
- Firmware paths (`warm`, `cold`, `host.py`) that skip the unit-type check, the known-file
  check (`KNOWN_SHA256`), the handshake, CRC verification or ACK/NAK handling.
- Untrusted input (`.ddp`, `.fdl`, backups, device replies) indexed without length or range
  checks, or passed to `eval`, `pickle`, `shell=True` or an unchecked zip extraction.
- Vendor files (Xantech firmware, installers, DLLs, manuals, `.ddp` samples) added to the repo.

## Flag as worth fixing

- Repeated logic that should be one parameterized function or a shared constant (DRY).
- Magic numbers without a named constant and a comment naming their source (a Dragon
  function, firmware address or doc section).
- Missing type hints on public functions, or missing docstrings on modules, public classes
  and ported functions (which should name the Dragon function they follow).
- Bare `except:`, `except Exception` that doesn't re-raise, or errors swallowed.
- Behaviour changes without a test, refusals without a test that they fire, or expected
  bytes in tests computed by the code under test.
- Docs in `docs/` that make a claim without a **[code]**, **[fw]**, **[manual]**, **[unit]** or
  **[inferred]** marker, or a marker that overstates the evidence.
- Leftover `print` debugging.

## Don't flag

- Long hex strings in tests; they are reference bytes.
- Dragon class and function names in comments and docstrings; they are citations.
- Style already consistent with the surrounding file.
