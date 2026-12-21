"""Errors raised by the MRC88 tools."""
from __future__ import annotations


class ProtocolError(Exception):
    """The device did not respond the way the Dragon software expects."""


class FirmwareFileError(Exception):
    """A .fdl/.bin file is malformed or is not for an MRC88."""


class UnitTypeError(Exception):
    """The unit is not one this firmware is for (e.g. an MRC88m); nothing was flashed."""


class SimulationError(Exception):
    """The host deviated from the protocol the simulated device implements (a bug here)."""
