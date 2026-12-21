# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cell scanner's console, as data: frequency plan, line splitting and one parser per line kind.

Every pattern here mirrors a P(...) format in apps/cell_scan/main/scan.c or app_main.c, or the shell in
apps/lab_shell.c (prompt "lte> ", lines end in \\r\\n). Pure functions, no I/O: the app and the tests share them."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

PROMPT = "lte>"

# --- frequency plan (scan.c: bands[], app_main.c: all_ranges[]) -------------------------------------------------

# (band, lo, hi) in units of 100 kHz, in the firmware's order: scan_band() returns the first match.
_BANDS = [
    (3, 18050, 18800), (2, 19300, 19900), (25, 19300, 19950), (70, 19950, 20200), (1, 21100, 21700),
    (4, 21100, 21550), (66, 21100, 22000), (23, 21800, 22000), (30, 23500, 23600), (7, 26200, 26900),
]

# Every FDD range the radio reaches, in kHz: what a plain `scan` covers.
ALL_RANGES_KHZ: list[tuple[int, int]] = [
    (1840000, 1880000), (1930000, 2020000), (2110000, 2200000), (2350000, 2360000), (2620000, 2690000),
]

SECONDS_PER_POINT = 0.152  # README: 3005 points in 455 s; `scan 1` (601 points) about 1.5 minutes
SECONDS_PER_POINT_WIDE = 0.326  # crystal not measured yet: the wide offset search (measured: 3005 points in 979 s)
SCAN_FINISH_SECONDS = 10  # after the last point: the result table, and measuring the crystal on the strongest cell


def scan_band(khz: int) -> int:
    """The band the firmware names for a raster point (0: none)."""
    for band, lo, hi in _BANDS:
        if lo * 100 <= khz <= hi * 100:
            return band
    return 0


def _band_ranges() -> dict[int, tuple[int, int]]:
    """What `scan <band>` covers: the first and last 100 kHz raster point in 1840-2780 MHz the firmware names so."""
    out: dict[int, tuple[int, int]] = {}
    for k in range(1840000, 2780001, 100):
        b = scan_band(k)
        if b:
            lo, _ = out.get(b, (k, k))
            out[b] = (lo, k)
    return out


BAND_RANGES_KHZ = _band_ranges()  # bands 4 and 23 never win scan_band(): `scan 4` is refused, as on the board


def points(lo_khz: int, hi_khz: int) -> int:
    return (hi_khz - lo_khz) // 100 + 1


def mhz(khz: int) -> str:
    return f"{khz // 1000}.{khz % 1000 // 100}"


def khz_of(mhz_text: str) -> int:
    """'2140.0' -> 2140000, rounded to the 100 kHz raster like the firmware's mhz_to_khz()."""
    return round(float(mhz_text) * 10) * 100


# --- events --------------------------------------------------------------------------------------------------------

@dataclass
class Event:
    """One console line, parsed. `line`: the text as printed (line end removed)."""
    line: str


@dataclass
class Prompt(Event):
    """The shell is idle and waits for a command. `echo`: what was typed after it ('' for the bare prompt)."""
    echo: str = ""


@dataclass
class Boot(Event):
    """ROM or bootloader output: the board just reset."""


@dataclass
class Log(Event):
    """An ESP-IDF log line (I (123) tag: ...)."""
    level: str = "I"


@dataclass
class Banner(Event):
    """`cell_scan <stamp> idf <version> reset=<reason> (receive only)`: the firmware started."""
    stamp: str = ""
    idf: str = ""
    reset_reason: int = 0
    mode: str = ""


@dataclass
class Ready(Event):
    """`cell_scan: ready; crystal <ppb> ppb (<note>)`: the stored crystal value at start (note: not measured yet)."""
    ppb: int = 0
    note: str = ""


@dataclass
class ScanRange(Event):
    """`scan: <lo> - <hi> MHz`: a scan starts on this range (one line per range)."""
    lo_khz: int = 0
    hi_khz: int = 0


@dataclass
class ScanCellFound(Event):
    """`scan: cell at <MHz> MHz PCI <n>[ (no MIB)]`: found during the scan; details come at its end."""
    khz: int = 0
    pci: int = 0
    no_mib: bool = False


@dataclass
class ScanCrystal(Event):
    """`scan: crystal <ppb> ppb from this cell`: the crystal is known now, the rest of the scan is faster."""
    ppb: int = 0


@dataclass
class ScanProgress(Event):
    """`scan: <MHz> MHz, <n> cells`: every 100 raster points (10 MHz)."""
    khz: int = 0
    cells: int = 0


@dataclass
class ScanDone(Event):
    """`scan: <points> points (<n> not tunable), <cells> cells, <s> s`: the summary before the table."""
    points: int = 0
    not_tunable: int = 0
    cells: int = 0
    seconds: int = 0


@dataclass
class ScanError(Event):
    """`scan: band <n> is not an FDD band this radio reaches`: nothing was scanned."""
    message: str = ""


@dataclass
class TableHeader(Event):
    """The result table's header: the rows (and then the JSON lines) follow."""


@dataclass
class TableRow(Event):
    """A row of the printed result table: only its free-text details column is not in the JSON line."""
    khz: int = 0
    pci: int = 0
    details: str = ""


@dataclass
class CellJson(Event):
    """`JSON {...}`: one cell of the result, every field (see the README's JSON example)."""
    cell: dict = field(default_factory=dict)


@dataclass
class Crystal(Event):
    """After a scan: the crystal measured on the strongest cell."""
    ppb: int = 0
    khz: int = 0
    pci: int = 0
    outcome: str = ""  # stored | kept | not stored
    stored_ppb: int | None = None


@dataclass
class CrystalRejected(Event):
    """`crystal: <ppb> ppb is beyond ...`: a measurement too far off to be used."""
    ppb: int = 0


@dataclass
class Xtal(Event):
    """`xtal`: the stored value (None: nothing stored yet)."""
    ppb: int | None = None


@dataclass
class XtalCleared(Event):
    """`xtal: cleared ...` or `xtal: clear failed`."""
    ok: bool = True


@dataclass
class LockStart(Event):
    """`lock: <MHz> MHz, a line about every second; any key stops`."""
    khz: int = 0


@dataclass
class LockReading(Event):
    """`lock: PCI <n> signal <dB> dB (relative) SNR <dB> dB [bar] offset <Hz> Hz`: one reading a second."""
    pci: int = 0
    signal_db: float = 0.0
    snr_db: float = 0.0
    offset_hz: int = 0


@dataclass
class LockNoCell(Event):
    """`lock: no cell[ with this PCI]`."""
    with_pci: bool = False


@dataclass
class LockImage(Event):
    """`lock: PCI <n> here is an image of a cell 16, 32 or 48 MHz away`."""
    pci: int = 0


@dataclass
class LockStopped(Event):
    """`lock: stopped`: by a key, or after 600 readings (10 minutes)."""
    pass


@dataclass
class LockError(Event):
    """`lock: <kHz> kHz is out of the radio's range`."""
    message: str = ""


@dataclass
class Selftest(Event):
    """`selftest: <n> cells, <n> wrong; noise only: <n> phantoms of <n>; per burst: ...`: passed if 0 and 0."""
    cells: int = 0
    wrong: int = 0
    phantoms: int = 0
    noise_runs: int = 0
    search_ms: int = 0
    identify_ms: int = 0


@dataclass
class SelftestBad(Event):
    """`selftest: ... BAD`: one failed test case (printed before the summary)."""
    pass


@dataclass
class Heap(Event):
    """`heap int_free=<b> int_min=<b> stack_unused=<b>`."""
    free: int = 0
    min_free: int = 0
    stack_unused: int = 0


@dataclass
class Other(Event):
    """Anything else (unknown commands, messages the TUI does not use): shown in the console only."""
    pass


# --- parsing -------------------------------------------------------------------------------------------------------

_F = r"(-?\d+\.\d)"  # one decimal, as the firmware prints MHz and dB
_PATTERNS: list[tuple[re.Pattern, object]] = [
    (re.compile(r"^scan: (\d+\.\d) - (\d+\.\d) MHz$"),
     lambda m, l: ScanRange(l, khz_of(m[1]), khz_of(m[2]))),
    (re.compile(r"^scan: cell at (\d+\.\d) MHz PCI (\d+)( \(no MIB\))?$"),
     lambda m, l: ScanCellFound(l, khz_of(m[1]), int(m[2]), bool(m[3]))),
    (re.compile(r"^scan: crystal (-?\d+) ppb from this cell"),
     lambda m, l: ScanCrystal(l, int(m[1]))),
    (re.compile(r"^scan: (\d+\.\d) MHz, (\d+) cells$"),
     lambda m, l: ScanProgress(l, khz_of(m[1]), int(m[2]))),
    (re.compile(r"^scan: (\d+) points \((\d+) not tunable\), (\d+) cells, (\d+) s$"),
     lambda m, l: ScanDone(l, int(m[1]), int(m[2]), int(m[3]), int(m[4]))),
    (re.compile(r"^scan: (band \d+ is not an FDD band.*)$"),
     lambda m, l: ScanError(l, m[1])),
    (re.compile(r"^\s*MHz\s+band\s+PCI\s+type"),
     lambda m, l: TableHeader(l)),
    (re.compile(r"^\s*(\d+\.\d)\s+\d+\s+(\d+)\s+(?:FDD|TDD)\s+(?:-|[\d.]+ MHz)\s+\S+\s+" + _F + r"\s+" + _F + r"\s*(.*)$"),
     lambda m, l: TableRow(l, khz_of(m[1]), int(m[2]), m[5].strip())),
    (re.compile(r"^JSON (\{.*\})\s*$"),
     lambda m, l: _cell_json(m, l)),
    (re.compile(r"^crystal: (-?\d+) ppb \(cell at (\d+\.\d) MHz, PCI (\d+)\)(.*)$"),
     lambda m, l: _crystal(m, l)),
    (re.compile(r"^crystal: (-?\d+) ppb is beyond"),
     lambda m, l: CrystalRejected(l, int(m[1]))),
    (re.compile(r"^xtal: (-?\d+) ppb \(stored\)$"),
     lambda m, l: Xtal(l, int(m[1]))),
    (re.compile(r"^xtal: nothing stored yet"),
     lambda m, l: Xtal(l, None)),
    (re.compile(r"^xtal: (cleared|clear failed)"),
     lambda m, l: XtalCleared(l, m[1] == "cleared")),
    (re.compile(r"^lock: (\d+\.\d) MHz, a line about every second"),
     lambda m, l: LockStart(l, khz_of(m[1]))),
    (re.compile(r"^lock: PCI\s+(\d+) signal\s+" + _F + r" dB \(relative\) SNR\s+" + _F
                + r" dB \[[#.]*\] offset\s+([+-]?\d+) Hz$"),
     lambda m, l: LockReading(l, int(m[1]), float(m[2]), float(m[3]), int(m[4]))),
    (re.compile(r"^lock: no cell( with this PCI)?$"),
     lambda m, l: LockNoCell(l, bool(m[1]))),
    (re.compile(r"^lock: PCI\s+(\d+) here is an image"),
     lambda m, l: LockImage(l, int(m[1]))),
    (re.compile(r"^lock: stopped$"),
     lambda m, l: LockStopped(l)),
    (re.compile(r"^lock: (.* out of the radio's range)$"),
     lambda m, l: LockError(l, m[1])),
    (re.compile(r"^selftest: (\d+) cells, (\d+) wrong; noise only: (\d+) phantoms of (\d+); "
                r"per burst: search (\d+) ms, identify (\d+) ms$"),
     lambda m, l: Selftest(l, *(int(m[i]) for i in range(1, 7)))),
    (re.compile(r"^selftest: .* BAD$"),
     lambda m, l: SelftestBad(l)),
    (re.compile(r"^heap int_free=(\d+) int_min=(\d+) stack_unused=(\d+)$"),
     lambda m, l: Heap(l, int(m[1]), int(m[2]), int(m[3]))),
    (re.compile(r"^cell_scan (\S+) idf (\S+) reset=(\d+) \((.*)\)$"),
     lambda m, l: Banner(l, m[1], m[2], int(m[3]), m[4])),
    (re.compile(r"^cell_scan: ready; crystal (-?\d+) ppb \(([^)]*)\)"),
     lambda m, l: Ready(l, int(m[1]), m[2])),
    (re.compile(r"^([IWED]) \(\d+\) "),
     lambda m, l: Log(l, m[1])),
    (re.compile(r"^(ESP-ROM:|Build:|rst:0x|Saved PC:|SPIWP:|mode:|load:0x|entry 0x|waiting for download)"),
     lambda m, l: Boot(l)),
]


def _cell_json(m: re.Match, line: str) -> Event:
    try:
        return CellJson(line, json.loads(m[1]))
    except ValueError:
        return Other(line)


def _crystal(m: re.Match, line: str) -> Crystal:
    tail = m[4]
    kept = re.search(r"stored (-?\d+) ppb is within", tail)
    if kept:
        outcome, stored = "kept", int(kept[1])
    elif "NOT stored" in tail:
        outcome, stored = "not stored", None
    else:
        outcome, stored = "stored", int(m[1])
    return Crystal(line, int(m[1]), khz_of(m[2]), int(m[3]), outcome, stored)


def parse_line(line: str) -> Event:
    """One complete console line (without its line end) as an event."""
    stripped = line.rstrip()
    if stripped.startswith(PROMPT):
        return Prompt(line, stripped[len(PROMPT):].strip())
    for pattern, make in _PATTERNS:
        m = pattern.match(stripped)
        if m:
            return make(m, stripped)
    return Other(stripped)


class LineSplitter:
    """Bytes from the port in, events out. A prompt is printed without a line end, so it is reported as soon as the
    partial line reads 'lte>' (once), and again with the typed echo when that line completes."""

    def __init__(self) -> None:
        self._buf = ""
        self._prompt_seen = False

    def feed(self, data: bytes) -> list[Event]:
        self._buf += data.decode("utf-8", errors="replace")
        events: list[Event] = []
        while "\n" in self._buf:
            raw, self._buf = self._buf.split("\n", 1)
            line = raw.replace("\r", "")
            ev = parse_line(line)
            # the idle prompt was reported already: a completed prompt line only carries the echo
            if isinstance(ev, Prompt) and self._prompt_seen and not ev.echo:
                self._prompt_seen = False
                continue
            self._prompt_seen = False
            if line.strip() or isinstance(ev, Prompt):
                events.append(ev)
        partial = self._buf.replace("\r", "")
        if partial.rstrip() == PROMPT and not self._prompt_seen:
            self._prompt_seen = True
            events.append(Prompt(partial, ""))
        return events
