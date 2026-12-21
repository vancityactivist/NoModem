# SPDX-License-Identifier: AGPL-3.0-or-later
"""Spectrum view: where the cells sit in the radio's five ranges and how strong they are.

One chart with a broken frequency axis (the ranges side by side, widths by span, ┊ between), or one range zoomed to
the full width. Bars: relative signal, in eighth blocks; colour: SNR. A ▼ follows a running scan; the axis is bright
where this session has scanned."""
from __future__ import annotations

from dataclasses import dataclass

from rich.text import Text
from textual.reactive import reactive
from textual.widget import Widget

from .protocol import ALL_RANGES_KHZ, BAND_RANGES_KHZ, mhz

BLOCKS = " ▁▂▃▄▅▆▇█"
GAP = 3  # columns between ranges: " ┊ "


def snr_style(snr: float) -> str:
    return "green" if snr >= 10 else "yellow" if snr >= 3 else "red"


@dataclass
class Segment:
    """One frequency range on screen: columns x0 .. x0+width-1 for lo .. hi kHz."""

    lo: int  # kHz
    hi: int
    x0: int  # first column
    width: int

    def col(self, khz: int) -> int:
        f = (khz - self.lo) / max(1, self.hi - self.lo)
        return self.x0 + min(self.width - 1, max(0, round(f * (self.width - 1))))

    def khz_at(self, x: int) -> int:
        return self.lo + round((x - self.x0) / max(1, self.width - 1) * (self.hi - self.lo))


def layout(width: int, ranges: list[tuple[int, int]], min_width: int = 9) -> list[Segment]:
    """Columns for each range: proportional to its span, at least min_width, GAP between."""
    usable = max(len(ranges) * min_width, width - GAP * (len(ranges) - 1))
    spans = [hi - lo for lo, hi in ranges]
    widths = [max(min_width, int(usable * s / sum(spans))) for s in spans]
    while sum(widths) > usable and max(widths) > min_width:  # give back what the minimums took
        widths[widths.index(max(widths))] -= 1
    segs, x = [], 0
    for (lo, hi), w in zip(ranges, widths):
        segs.append(Segment(lo, hi, x, w))
        x += w + GAP
    return segs


class Spectrum(Widget):
    """cells: dicts from the JSON lines (mhz, pci, signal_db, snr_db). scanned: (lo, hi) kHz intervals covered."""

    DEFAULT_CSS = "Spectrum { height: auto; min-height: 14; }"
    BAR_ROWS = 8

    zoom: reactive[int] = reactive(-1)  # -1: all ranges, else the index into ALL_RANGES_KHZ
    cursor_khz: reactive[int | None] = reactive(None)
    selected: reactive[tuple[int, int] | None] = reactive(None)  # (khz, pci) of the table's row

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self.cells: list[dict] = []
        self.scanned: list[tuple[int, int]] = []

    def set_data(self, cells: list[dict], scanned: list[tuple[int, int]]) -> None:
        self.cells, self.scanned = cells, scanned
        self.refresh(layout=True)

    def cycle_zoom(self, step: int) -> None:
        n = len(ALL_RANGES_KHZ)
        self.zoom = (self.zoom + 1 + step) % (n + 1) - 1

    def get_content_height(self, container, viewport, width: int) -> int:
        return self.BAR_ROWS + 6

    def _is_scanned(self, khz: int) -> bool:
        return any(lo <= khz <= hi for lo, hi in self.scanned)

    def render(self) -> Text:
        """Rows: band names, scan cursor, BAR_ROWS of bars, axis, MHz labels, PCI labels."""
        width = max(30, self.size.width)
        ranges = ALL_RANGES_KHZ if self.zoom < 0 else [ALL_RANGES_KHZ[self.zoom]]
        segs = layout(width, ranges)
        total = segs[-1].x0 + segs[-1].width
        rows = self.BAR_ROWS
        eighths = rows * 8

        # bar heights per column: the strongest cell there wins
        def cell_khz(c: dict) -> int:
            return round(float(c["mhz"]) * 10) * 100

        sigs = [float(c["signal_db"]) for c in self.cells if "signal_db" in c]
        lo_s, hi_s = (min(sigs) - 8, max(sigs)) if sigs else (0.0, 1.0)
        cols: dict[int, tuple[int, dict]] = {}
        for c in self.cells:
            k = cell_khz(c)
            seg = next((s for s in segs if s.lo <= k <= s.hi), None)
            if seg is None:
                continue
            if "signal_db" not in c:  # found, not measured yet: a dim marker of half height
                level = eighths // 2
            elif hi_s == lo_s:
                level = eighths
            else:
                level = max(2, round((float(c["signal_db"]) - lo_s) / (hi_s - lo_s) * eighths))
            x = seg.col(k)
            if x not in cols or cols[x][0] < level:
                cols[x] = (level, c)

        out = Text(no_wrap=True, overflow="crop")

        # band names over their sub-spans
        line = [" "] * total
        for band, (blo, bhi) in sorted(BAND_RANGES_KHZ.items(), key=lambda kv: kv[1]):
            for s in segs:
                a, b = max(blo, s.lo), min(bhi, s.hi)
                if a >= b:
                    continue
                x0, x1 = s.col(a), s.col(b)
                label = f"B{band}"
                if x1 - x0 + 1 >= len(label):
                    start = x0 + (x1 - x0 + 1 - len(label)) // 2
                    if all(ch == " " for ch in line[start:start + len(label)]):
                        line[start:start + len(label)] = list(label)
        out.append("".join(line) + "\n", style="bold cyan")

        # scan cursor
        line = [" "] * total
        if self.cursor_khz is not None:
            for s in segs:
                if s.lo <= self.cursor_khz <= s.hi:
                    line[s.col(self.cursor_khz)] = "▼"
        out.append("".join(line) + "\n", style="bold magenta")

        # bars, top row first
        for r in range(rows):
            floor = (rows - 1 - r) * 8
            for x in range(total):
                if x in cols:
                    level, c = cols[x]
                    fill = level - floor
                    ch = BLOCKS[8] if fill >= 8 else BLOCKS[fill] if fill > 0 else " "
                    sel = self.selected == (cell_khz(c), int(c["pci"]))
                    colour = snr_style(float(c["snr_db"])) if "snr_db" in c else "grey62"
                    style = "bold bright_cyan" if sel else colour  # the table's row: cyan
                    out.append(ch, style=style if ch != " " else "")
                else:
                    out.append(self._gap_char(x, segs), style="dim")
            out.append("\n")

        # axis: bright where scanned
        for x in range(total):
            s = self._seg_at(x, segs)
            if s is None:
                out.append(self._gap_char(x, segs), style="dim")
            else:
                out.append("━" if self._is_scanned(s.khz_at(x)) else "─",
                           style="bold" if self._is_scanned(s.khz_at(x)) else "dim")
        out.append("\n")

        # frequency labels at each range's ends
        line = [" "] * total
        for s in segs:
            a, b = mhz(s.lo).removesuffix(".0"), mhz(s.hi).removesuffix(".0")
            line[s.x0:s.x0 + len(a)] = list(a)
            if s.width >= len(a) + len(b) + 1:
                line[s.x0 + s.width - len(b):s.x0 + s.width] = list(b)
        out.append("".join(line)[:total] + "\n", style="dim")

        # PCI labels under the bars, strongest first, no overlaps
        line = [" "] * total
        sel_span = None
        for x, (level, c) in sorted(cols.items(), key=lambda kv: -kv[1][0]):
            label = str(c["pci"])
            start = max(0, min(total - len(label), x - len(label) // 2))
            if all(ch == " " for ch in line[max(0, start - 1):start + len(label) + 1]):
                line[start:start + len(label)] = list(label)
                if self.selected == (cell_khz(c), int(c["pci"])):
                    sel_span = (start, start + len(label))
        text = Text("".join(line), style="bold")
        if sel_span:
            text.stylize("reverse bright_cyan", *sel_span)
        out.append(text)
        return out

    @staticmethod
    def _seg_at(x: int, segs: list[Segment]) -> Segment | None:
        return next((s for s in segs if s.x0 <= x < s.x0 + s.width), None)

    def _gap_char(self, x: int, segs: list[Segment]) -> str:
        for s in segs[:-1]:
            if x == s.x0 + s.width + GAP // 2:
                return "┊"
        return " "
