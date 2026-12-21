"""Compile a project and send it to the unit: what `upload` and the editor's Upload both run.

Compiling comes first and is separate, so a project this port cannot build never reaches the unit.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from .build import ProjectBuilder
from .checksum import MACRO_TABLE_IDS, describe, expected_checksums
from .ddp import parse_ddp
from .host import Mrc88Host
from .projectfile import apply_project
from .recovery import project_backup

log = logging.getLogger("mrc88")


@dataclass(frozen=True)
class CompiledProject:
    """What `send_project` sends: the tables, and the backup copy stored in the unit under `name`."""

    name: str
    tables: dict[str, bytes]
    backup: bytes


def compile_project(path: Path) -> CompiledProject:
    """Apply a project.toml to its base .ddp (or read a .ddp), then build its tables as Dragon's
    `CDEPrjBuilderMrc88` does. Raises before anything is sent if the project cannot be built."""
    if path.suffix == ".toml":
        applied = apply_project(path)
        log_changes(applied.base, applied.changes)
        ddp, name = applied.ddp, applied.base.name
    else:
        ddp, name = path.read_bytes(), path.name
    tables = ProjectBuilder(parse_ddp(ddp)).build()
    backup = project_backup(name, ddp)
    log.info("Compiled %s: %d tables, %d bytes; backup %d bytes", name, len(tables),
             sum(map(len, tables.values())), len(backup))
    return CompiledProject(name, tables, backup)


def send_project(host: Mrc88Host, compiled: CompiledProject) -> bool:
    """Replace the unit's project with `compiled`, then compare the checksums the unit reports with
    the ones the compiled project should give. True when they all match."""
    host.upload_project(compiled.backup, compiled.tables)
    macros = {k: v for k, v in compiled.tables.items() if k in MACRO_TABLE_IDS}
    expected = describe(expected_checksums(macros, compiled.backup))
    reported = describe(host.checksums_after_upload())
    for name, value in reported.items():
        log.info("%-15s unit %04X, expected %04X%s", name, value, expected[name],
                 "" if value == expected[name] else "  MISMATCH")
    if reported != expected:
        log.error("The unit's checksums do not match the project that was sent.")
        return False
    log.info("Upload verified: the unit's checksums match the compiled project.")
    return True


def log_changes(base: Path, changes: list[str]) -> None:
    log.info("Applied to %s: %s", base, "no changes" if not changes else f"{len(changes)} changes")
    for change in changes:
        log.info("  %s", change)
