"""Serve the simulated MRC88 on a serial device, so other software (Dragon under Wine, via a
pseudo-terminal pair) can talk to it. Saves every table the host transfers."""
from __future__ import annotations

import logging
import os
import select
import termios
import threading
import tty
from pathlib import Path

from .errors import SimulationError
from .ports import PROTOCOL_BAUD
from .simulator import SimulatedMrc88

log = logging.getLogger("mrc88")
wire = logging.getLogger("mrc88.wire")

HANDSHAKE_REPEAT = 1.0  # the real unit keeps sending 0xFF while DTR is asserted


def open_raw(device: str) -> int:
    fd = os.open(device, os.O_RDWR | os.O_NOCTTY)
    tty.setraw(fd)
    attrs = termios.tcgetattr(fd)
    attrs[4] = attrs[5] = termios.B9600
    termios.tcsetattr(fd, termios.TCSANOW, attrs)
    return fd


def save_received(device: SimulatedMrc88, capture: Path, start: int) -> int:
    for number, (sequence, table_id, data) in enumerate(device.received[start:], start=start + 1):
        path = capture / f"{number:03d}-seq{sequence:02x}-id{table_id:02x}.bin"
        path.write_bytes(data)
        log.info("captured %s (%d bytes)", path.name, len(data))
    return len(device.received)


def serve(
    device_path: str, capture: Path, device: SimulatedMrc88, stop: threading.Event | None = None
) -> None:
    capture.mkdir(parents=True, exist_ok=True)
    fd = open_raw(device_path)
    saved = 0
    try:
        device.open(PROTOCOL_BAUD)
        waiting = True  # no byte from the host since the session started
        while stop is None or not stop.is_set():
            if device.out:
                wire.debug("DEV > %s", device.out.hex(" "))
                os.write(fd, bytes(device.out))
                device.out.clear()
            readable, _, _ = select.select([fd], [], [], HANDSHAKE_REPEAT)
            if not readable:
                if waiting:
                    device.out.append(0xFF)
                continue
            data = os.read(fd, 4096)
            if not data:
                raise SimulationError(f"{device_path} closed")
            wire.debug("HOST> %s", data.hex(" "))
            for byte in data:
                waiting = False
                try:
                    device.feed(bytes([byte]))
                except SimulationError as exc:
                    log.error("session aborted: %s", exc)
                    device.close()
                if not device.active:
                    saved = save_received(device, capture, saved)
                    log.info("session ended")
                    device.close()
                    device.open(PROTOCOL_BAUD)
                    waiting = True
    finally:
        save_received(device, capture, saved)
        os.close(fd)
