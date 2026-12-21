# SPDX-License-Identifier: AGPL-3.0-or-later
"""A simulated cell scanner board for --demo and the tests: the same shell (prompt, echo, one command at a time) and
the same output formats as apps/cell_scan, with made-up cells (the README's example values, test network 001/01).
Port-compatible: read() / write() / close()."""
from __future__ import annotations

import json
import math
import queue
import random
import threading
import time

from .protocol import ALL_RANGES_KHZ, BAND_RANGES_KHZ, SECONDS_PER_POINT, khz_of, mhz

DEMO_CELLS = [
    dict(khz=1862500, band=3, pci=214, nprb=100, ports=4, signal=-41.3, snr=14.2, sib1=None),
    dict(khz=2140000, band=1, pci=37, nprb=50, ports=2, signal=-47.8, snr=9.6,
         sib1=dict(plmn=["001-01", "999-99"], tac=4321, cell_id=26113, barred=False)),
    dict(khz=2145000, band=1, pci=211, nprb=50, ports=2, signal=-55.2, snr=4.1, sib1=None),
    dict(khz=2655000, band=7, pci=402, nprb=100, ports=2, signal=-50.9, snr=7.7, sib1=None),
]


class FakeBoard:
    """speed: time runs this many times faster (scans, the meter's seconds). lock_readings: the meter's limit
    (600 on the board). seed: fixed noise, for tests. measure_crystal=False: the cells are too weak to measure
    the crystal on (the board then prints no crystal line after the scan)."""

    path = "demo (simulated board)"

    def __init__(self, speed: float = 1.0, timeout: float = 0.1, seed: int | None = None,
                 lock_readings: int = 600, measure_crystal: bool = True) -> None:
        self.speed, self.timeout, self.lock_readings = speed, timeout, lock_readings
        self.measure_crystal = measure_crystal
        self._out: queue.Queue[bytes] = queue.Queue()
        self._line = ""
        self._busy = threading.Event()
        self._stop_lock = threading.Event()
        self._closed = False
        self._xtal: int | None = None
        self._rand = random.Random(seed)
        self._emit("ESP-ROM:esp32s3-20210327\n")
        self._emit("cell_scan demo idf v6.1.1 reset=1 (receive only)\n")
        self._emit("cell_scan: ready; crystal 0 ppb (not measured yet). Commands: scan [band | from to], "
                   "lock <MHz> [PCI], xtal [clear], selftest, diag <MHz>\n")
        self._emit("lte> ")

    # -- Port interface --
    def read(self, n: int = 4096) -> bytes:
        if self._closed:
            raise OSError("closed")
        try:
            data = self._out.get(timeout=self.timeout)
        except queue.Empty:
            return b""
        while len(data) < n:
            try:
                data += self._out.get_nowait()
            except queue.Empty:
                break
        return data

    def write(self, data: bytes) -> int:
        for ch in data.decode("utf-8", errors="replace"):
            if self._busy.is_set():
                self._stop_lock.set()  # lock: any key stops; other commands ignore input until done
                continue
            if ch in "\r\n":
                if ch == "\n" and not self._line:
                    continue
                self._emit("\n")
                cmd, self._line = self._line.strip(), ""
                self._busy.set()
                threading.Thread(target=self._run, args=(cmd,), daemon=True).start()
            elif ch in "\x08\x7f":
                if self._line:
                    self._line = self._line[:-1]
                    self._emit("\b \b")
            elif ch == "\x03":
                self._line = ""
                self._emit("^C\nlte> ")
            else:
                self._line += ch
                self._emit(ch)
        return len(data)

    def close(self) -> None:
        self._closed = True
        self._stop_lock.set()

    # -- the shell --
    def _emit(self, text: str) -> None:
        self._out.put(text.replace("\n", "\r\n").encode())

    def _sleep(self, seconds: float) -> None:
        time.sleep(seconds / self.speed)

    def _run(self, cmd: str) -> None:
        w = cmd.split()
        try:
            if not w:
                pass
            elif w[0] == "scan" and len(w) <= 3:
                self._scan(w)
            elif w[0] == "lock" and len(w) in (2, 3):
                self._lock(khz_of(w[1]), int(w[2]) if len(w) == 3 else -1)
            elif w[0] == "xtal":
                if len(w) == 2 and w[1] == "clear":
                    self._xtal = None
                    self._emit("xtal: cleared; the next scan measures it again\n")
                elif self._xtal is not None:
                    self._emit(f"xtal: {self._xtal} ppb (stored)\n")
                else:
                    self._emit("xtal: nothing stored yet; a scan that finds a cell measures it\n")
            elif w[0] == "selftest":
                self._sleep(3)
                self._emit("selftest: 30 cells, 0 wrong; noise only: 0 phantoms of 10; "
                           "per burst: search 41 ms, identify 534 ms\n")
            elif w[0] == "heap":
                self._emit("heap int_free=25992 int_min=23044 stack_unused=11388\n")
            else:
                self._emit(f"unknown command: {w[0]}\n")
        finally:
            self._stop_lock.clear()
            self._busy.clear()
            self._emit("lte> ")

    def _scan(self, w: list[str]) -> None:
        if len(w) == 3:
            ranges = [(khz_of(w[1]), khz_of(w[2]))]
        elif len(w) == 2:
            band = int(w[1])
            if band not in BAND_RANGES_KHZ:
                self._emit(f"scan: band {band} is not an FDD band this radio reaches\n")
                return
            ranges = [BAND_RANGES_KHZ[band]]
        else:
            ranges = ALL_RANGES_KHZ
        t0, pts, found = time.monotonic(), 0, []
        for lo, hi in ranges:
            self._emit(f"scan: {mhz(lo)} - {mhz(hi)} MHz\n")
            for k in range(lo, hi + 1, 100):
                self._sleep(SECONDS_PER_POINT)
                for c in DEMO_CELLS:
                    if c["khz"] == k:
                        found.append(c)
                        self._emit(f"scan: cell at {mhz(k)} MHz PCI {c['pci']}\n")
                        if self._xtal is None and len(found) == 1:
                            self._emit("scan: crystal 9620 ppb from this cell; offset search now +-15 kHz\n")
                if pts % 100 == 99:
                    self._emit(f"scan: {mhz(k)} MHz, {len(found)} cells\n")
                pts += 1
        self._emit(f"scan: {pts} points (0 not tunable), {len(found)} cells, "
                   f"{(time.monotonic() - t0) * self.speed:.0f} s\n")
        self._print(found)
        if found and self.measure_crystal:
            best = max(found, key=lambda c: c["signal"])
            ppb = 9617
            if self._xtal is not None and abs(self._xtal - ppb) <= 1000:
                self._emit(f"crystal: {ppb} ppb (cell at {mhz(best['khz'])} MHz, PCI {best['pci']}), "
                           f"stored {self._xtal} ppb is within 1000 ppb: kept\n")
            else:
                self._xtal = ppb
                self._emit(f"crystal: {ppb} ppb (cell at {mhz(best['khz'])} MHz, PCI {best['pci']}), stored\n")

    def _print(self, cells: list[dict]) -> None:
        self._emit("\n   MHz   band  PCI  type  width   ports  signal (dB, relative)  SNR (dB)  details\n")
        for c in cells:
            s = c["sib1"]
            if s:
                details = f"PLMN {' '.join(p.replace('-', '/') for p in s['plmn'])} TAC {s['tac']} cell {s['cell_id']}"
            elif c["nprb"] != 50:
                details = "details: 10 MHz cells only for now"
            else:
                details = "no SIB1 (weak?)"
            width = f"{c['nprb'] / 5:g} MHz"
            self._emit(f"{c['khz'] // 1000:6d}.{c['khz'] % 1000 // 100} {c['band']:4d}  {c['pci']:3d}  FDD   "
                       f"{width:<7s} {c['ports']:5d}  {c['signal']:21.1f}  {c['snr']:8.1f}  {details}\n")
        self._emit("\n")
        for c in cells:
            j = dict(mhz=float(mhz(c["khz"])), band=c["band"], pci=c["pci"], duplex="FDD", cp="normal",
                     signal_db=c["signal"], snr_db=c["snr"], prb=c["nprb"], ports=c["ports"],
                     offset_hz=self._rand.randint(-60, 60), xtal_ppb=9617 + self._rand.randint(-20, 20))
            if c["sib1"]:
                j.update(c["sib1"])
            self._emit("JSON " + json.dumps(j, separators=(",", ":")) + "\n")

    def _lock(self, khz: int, pci: int) -> None:
        if not 1840000 <= khz <= 2780000:
            self._emit(f"lock: {khz} kHz is out of the radio's range\n")
            return
        self._emit(f"lock: {mhz(khz)} MHz, a line about every second; any key stops\n")
        cell = next((c for c in DEMO_CELLS if abs(c["khz"] - khz) <= 100 and pci in (-1, c["pci"])), None)
        t = 0.0
        for _ in range(self.lock_readings):  # the firmware stops after 600 (10 min)
            if self._stop_lock.wait(1.0 / self.speed):
                break
            t += 1
            if cell is None:
                self._emit("lock: no cell" + ("" if pci < 0 else " with this PCI") + "\n")
                continue
            # a slow swing, as if someone moves the antenna, plus noise
            swing = 4 * math.sin(t / 6)
            sig = cell["signal"] + swing + self._rand.gauss(0, 0.6)
            snr = max(-5.0, cell["snr"] + swing * 0.8 + self._rand.gauss(0, 0.5))
            k = int(max(0, min(20, snr)))
            bar = "#" * k + "." * (20 - k)
            self._emit(f"lock: PCI {cell['pci']:3d} signal {sig:6.1f} dB (relative) SNR {snr:5.1f} dB [{bar}] "
                       f"offset {self._rand.randint(-40, 40):+6d} Hz\n")
        self._emit("lock: stopped\n")
