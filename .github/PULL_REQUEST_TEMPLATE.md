## What and why

<!-- What this changes and why. Link the issue: "Closes #N" or "Refs #N". -->

## How it was checked

<!-- Commands you ran and what they showed. -->

## Checklist

- [ ] `python3 -m unittest discover tests` passes, with tests for the new behaviour
- [ ] `uvx ruff check` is clean
- [ ] Builder changes: `tools/re/comparetables.py` matches Dragon on both sample projects
- [ ] Unconfirmed features are refused with an error, not guessed
- [ ] Docs updated, with accurate **[code]** / **[fw]** / **[manual]** / **[unit]** / **[inferred]** markers
- [ ] Standard library only; no vendor files or personal data added
- [ ] Follows [CONTRIBUTING.md](../blob/main/CONTRIBUTING.md); Copilot review comments addressed or answered
