"""Serial port access (POSIX termios) and the byte-level wire log."""
from __future__ import annotations

import fcntl
import logging
import os
import select
import struct
import termios
import time
from typing import ClassVar, Protocol

from .errors import ProtocolError

wire = logging.getLogger("mrc88.wire")

PROTOCOL_BAUD = 9600
BOOTSTRAP_BAUD = 1200
READ_SOME_MAX = 256


class Port(Protocol):
    def open(self, baud: int) -> None: ...
    def close(self) -> None: ...
    def write(self, data: bytes) -> None: ...
    def read(self, n: int, timeout: float) -> bytes: ...
    def drain(self) -> None: ...
    def set_dtr(self, on: bool) -> None: ...
    def set_rts(self, on: bool) -> None: ...
    def sleep(self, seconds: float) -> None: ...


class SerialPort:
    """POSIX serial port: raw 8N1, no flow control, DTR/RTS driven by hand."""

    _SPEEDS: ClassVar[dict[int, int]] = {BOOTSTRAP_BAUD: termios.B1200, PROTOCOL_BAUD: termios.B9600}

    def __init__(self, device: str) -> None:
        self.device = device
        self.fd: int | None = None

    def open(self, baud: int) -> None:
        self.close()
        speed = self._SPEEDS[baud]
        # O_NONBLOCK so open() doesn't wait for carrier detect; cleared right after.
        fd = os.open(self.device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            cc = termios.tcgetattr(fd)[6]
            cc[termios.VMIN] = 0
            cc[termios.VTIME] = 0
            cflag = termios.CS8 | termios.CREAD | termios.CLOCAL
            termios.tcsetattr(fd, termios.TCSANOW, [0, 0, cflag, 0, speed, speed, cc])
            fcntl.fcntl(fd, fcntl.F_SETFL, fcntl.fcntl(fd, fcntl.F_GETFL) & ~os.O_NONBLOCK)
            termios.tcflush(fd, termios.TCIOFLUSH)
        except OSError:
            os.close(fd)
            raise
        self.fd = fd
        # Same line state as the Windows DCB Dragon uses: DTR on at open, RTS off.
        self.set_dtr(True)
        self.set_rts(False)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def _require_fd(self) -> int:
        if self.fd is None:
            raise ProtocolError(f"{self.device} is not open")
        return self.fd

    def write(self, data: bytes) -> None:
        fd = self._require_fd()
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view) :]

    def read(self, n: int, timeout: float) -> bytes:
        fd = self._require_fd()
        buf = bytearray()
        deadline = time.monotonic() + timeout
        while len(buf) < n:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProtocolError(
                    f"timed out after {timeout:g}s waiting for {n} byte(s); "
                    f"got {buf.hex(' ') or 'nothing'}"
                )
            readable, _, _ = select.select([fd], [], [], remaining)
            if not readable:
                continue
            chunk = os.read(fd, n - len(buf))
            if not chunk:
                raise ProtocolError(f"{self.device} hung up")
            buf += chunk
        return bytes(buf)

    def read_some(self, timeout: float) -> bytes:
        """What has arrived, waiting up to `timeout` for the first byte; b"" if nothing came.
        For the control protocol, where the unit may send at any time."""
        fd = self._require_fd()
        readable, _, _ = select.select([fd], [], [], timeout)
        if not readable:
            return b""
        chunk = os.read(fd, READ_SOME_MAX)
        if not chunk:
            raise ProtocolError(f"{self.device} hung up")
        return chunk

    def drain(self) -> None:
        termios.tcdrain(self._require_fd())

    def _modem_line(self, bit: int, on: bool) -> None:
        request = termios.TIOCMBIS if on else termios.TIOCMBIC
        fcntl.ioctl(self._require_fd(), request, struct.pack("I", bit))

    def set_dtr(self, on: bool) -> None:
        self._modem_line(termios.TIOCM_DTR, on)

    def set_rts(self, on: bool) -> None:
        self._modem_line(termios.TIOCM_RTS, on)

    def sleep(self, seconds: float) -> None:
        time.sleep(seconds)


def _hex_lines(data: bytes, width: int = 32) -> str:
    return "\n      ".join(data[i : i + width].hex(" ") for i in range(0, len(data), width))


class LoggedPort:
    """Logs every line change and byte to the mrc88.wire logger (DEBUG)."""

    def __init__(self, inner: Port) -> None:
        self.inner = inner

    def open(self, baud: int) -> None:
        wire.debug("OPEN  %d 8N1", baud)
        self.inner.open(baud)

    def close(self) -> None:
        wire.debug("CLOSE")
        self.inner.close()

    def write(self, data: bytes) -> None:
        wire.debug("TX    %s", _hex_lines(data))
        self.inner.write(data)

    def read(self, n: int, timeout: float) -> bytes:
        data = self.inner.read(n, timeout)
        wire.debug("RX    %s", _hex_lines(data))
        return data

    def drain(self) -> None:
        self.inner.drain()

    def set_dtr(self, on: bool) -> None:
        wire.debug("DTR   %d", on)
        self.inner.set_dtr(on)

    def set_rts(self, on: bool) -> None:
        wire.debug("RTS   %d", on)
        self.inner.set_rts(on)

    def sleep(self, seconds: float) -> None:
        wire.debug("WAIT  %g ms", seconds * 1000)
        self.inner.sleep(seconds)
