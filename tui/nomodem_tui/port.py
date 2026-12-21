# SPDX-License-Identifier: AGPL-3.0-or-later
"""The board's USB-Serial-JTAG console, opened without resetting the chip.

Same rule as scripts/lab/board.py: pyserial sets DTR, then RTS, one after the other, and passes through "RTS without
DTR", which resets the S3 (often into download mode). So the port is opened raw: termios raw, CLOCAL|CREAD, HUPCL
cleared, and no ioctl that touches DTR or RTS. Connecting therefore never interrupts a running scan."""
from __future__ import annotations

import fcntl
import glob
import os
import select
import sys
import termios
import time


class PortBusy(OSError):
    """Another program (idf.py monitor, screen, ...) has the port open."""


def find_ports() -> list[str]:
    """Candidate console ports, most likely first: Espressif's USB-Serial-JTAG by id (Linux), then USB modems."""
    if sys.platform == "darwin":
        pats = ["/dev/cu.usbmodem*"]
    else:
        pats = ["/dev/serial/by-id/*Espressif*", "/dev/ttyACM*"]
    seen: list[str] = []
    for p in pats:
        for path in sorted(glob.glob(p)):
            real = os.path.realpath(path)
            if real not in (os.path.realpath(s) for s in seen):
                seen.append(path)
    return seen


class Port:
    """read(): up to `timeout` seconds for data, b'' if none; OSError once the USB is gone (reset, unplugged).
    write(): everything, or TimeoutError after write_timeout. One user at a time (exclusive advisory lock)."""

    def __init__(self, path: str, timeout: float = 0.1, write_timeout: float = 2.0) -> None:
        self.path, self.timeout, self.write_timeout = path, timeout, write_timeout
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        try:
            try:
                fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise PortBusy(f"{path} is in use by another program (close idf.py monitor / screen)") from e
            a = termios.tcgetattr(self.fd)
            a[0] = 0  # iflag: raw
            a[1] = 0  # oflag
            a[2] = (a[2] & ~(termios.HUPCL | termios.CSIZE | termios.PARENB | termios.CSTOPB)) | \
                termios.CS8 | termios.CLOCAL | termios.CREAD  # HUPCL cleared: closing does not drop DTR either
            a[3] = 0  # lflag: no echo, no canonical mode
            a[6][termios.VMIN] = 0
            a[6][termios.VTIME] = 0
            termios.tcsetattr(self.fd, termios.TCSANOW, a)  # speed kept: never B0 (that would hang up)
        except BaseException:
            os.close(self.fd)
            raise

    def read(self, n: int = 4096) -> bytes:
        if not select.select([self.fd], [], [], self.timeout)[0]:
            return b""
        try:
            data = os.read(self.fd, n)
        except BlockingIOError:
            return b""
        if not data:
            raise OSError(f"{self.path}: the board reset or the USB went away")
        return data

    def write(self, data: bytes) -> int:
        view, end = memoryview(bytes(data)), time.monotonic() + self.write_timeout
        while view:
            left = end - time.monotonic()
            if left <= 0 or not select.select([], [self.fd], [], left)[1]:
                raise TimeoutError(f"{self.path}: write timed out")
            try:
                view = view[os.write(self.fd, view):]
            except BlockingIOError:
                pass
        return len(data)

    def close(self) -> None:
        try:
            os.close(self.fd)
        except OSError:
            pass
