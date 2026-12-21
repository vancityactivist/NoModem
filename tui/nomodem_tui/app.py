# SPDX-License-Identifier: AGPL-3.0-or-later
"""NoModem TUI: a terminal front end for the cell scanner firmware (apps/cell_scan).

It only types the console commands a person would (scan, lock, xtal, selftest, heap) and reads the replies, so it
needs no firmware change. One command runs at a time on the board: the shell's prompt says when it is idle."""
from __future__ import annotations

import json
import statistics
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Grid, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (Button, Checkbox, DataTable, Digits, Footer, Input, Label, ProgressBar, RichLog, Select,
                             Sparkline, Static, TabbedContent, TabPane)
from textual.worker import get_current_worker

from . import protocol as p
from .port import Port, PortBusy, find_ports
from .spectrum import Spectrum, snr_style

BAND_ORDER = [1, 3, 7, 2, 66, 25, 70, 30]  # most common first; 4 and 23 are never named by the firmware


def scan_choices() -> list[tuple[str, str]]:
    total = sum(p.points(lo, hi) for lo, hi in p.ALL_RANGES_KHZ)
    out = [(f"All bands · 1840–2690 MHz · ~{total * p.SECONDS_PER_POINT / 60:.0f} min", "all")]
    for b in BAND_ORDER:
        lo, hi = p.BAND_RANGES_KHZ[b]
        secs = p.points(lo, hi) * p.SECONDS_PER_POINT
        dur = f"~{secs / 60:.1f} min" if secs >= 60 else f"~{secs:.0f} s"
        span = f"{p.mhz(lo).removesuffix('.0')}–{p.mhz(hi).removesuffix('.0')}"
        out.append((f"Band {b:<2} · {span} MHz · {dur}", str(b)))
    return out


def plan_for(choice: str) -> list[tuple[int, int]]:
    return list(p.ALL_RANGES_KHZ) if choice == "all" else [p.BAND_RANGES_KHZ[int(choice)]]


def cell_key(khz: int, pci: int) -> str:
    return f"{khz}-{pci}"


def fmt_duration(s: float) -> str:
    s = max(0, int(s))
    return f"{s // 60}:{s % 60:02d}"


class Confirm(ModalScreen[bool]):
    """A yes/cancel question; dismissed with True for yes."""

    def __init__(self, question: str, yes: str = "Yes") -> None:
        super().__init__()
        self.question, self.yes = question, yes

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.question, id="question")
            with Horizontal(id="dialog-buttons"):
                yield Button(self.yes, variant="error", id="yes")
                yield Button("Cancel", variant="primary", id="no")

    @on(Button.Pressed)
    def answer(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "yes")


class NoModemApp(App):
    """The app. port_factory() opens the board (a Port, or a FakeBoard for --demo); a thread reads it and hands
    parsed events to handle(). self.state follows the board's shell: offline (no port), unknown (just connected),
    idle (prompt seen: commands allowed), scan / lock / busy (a command runs), booting (the board reset).
    export_dir: where `e` saves scans (default ~/nomodem-scans)."""

    TITLE = "NoModem"
    SUB_TITLE = "LTE cell scanner"
    CSS_PATH = "app.tcss"

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("escape", "leave_input", "Leave text box", show=False),
        Binding("s", "scan", "Scan"),
        Binding("enter", "lock_selected", "Lock on cell", show=False),
        Binding("l", "lock_selected", "Lock on cell"),
        Binding("x", "stop_lock", "Stop lock"),
        Binding("h", "toggle_hide", "Hide IDs"),
        Binding("e", "export", "Export"),
        Binding("left_square_bracket", "zoom(-1)", "Zoom ←", show=False),
        Binding("right_square_bracket", "zoom(1)", "Zoom →", show=False),
        Binding("1", "tab('scan')", "Scan", show=False),
        Binding("2", "tab('signal')", "Signal", show=False),
        Binding("3", "tab('spectrum')", "Spectrum", show=False),
        Binding("4", "tab('board')", "Board", show=False),
        Binding("5", "tab('console')", "Console", show=False),
    ]

    def __init__(self, port_factory: Callable[[], object], export_dir: Path | None = None) -> None:
        super().__init__()
        self.port_factory = port_factory
        self.export_dir = export_dir or Path.home() / "nomodem-scans"
        self.port = None
        self.port_name = ""
        self.state = "offline"  # offline | unknown | idle | scan | lock | busy | booting
        self.link_note = "looking for the board…"
        self.firmware = ""
        self.crystal: int | None = None
        self.crystal_note = ""
        self.hide_ids = False
        # scan
        self.cells: dict[str, dict] = {}
        self.details: dict[str, str] = {}
        self.scanned: list[tuple[int, int]] = []
        self.plan: list[tuple[int, int]] = []
        self.range_idx = -1
        self.scan_t0 = 0.0
        self.cursor = None  # (khz, monotonic time) last reported by the board
        self.found_this_scan = 0
        self.rate = p.SECONDS_PER_POINT  # seconds per raster point: the prior, then blended with the board's pace
        self.prior_rate = p.SECONDS_PER_POINT
        self.scan_done_cells: int | None = None  # cells the finished scan reported
        self.crystal_this_scan = False  # the board printed a crystal line after it
        self.sort_col, self.sort_rev = "mhz", False
        # lock
        self.lock_khz: int | None = None
        self.lock_pci: int | None = None
        self.lock_t0 = 0.0
        self.sig_hist: deque[float] = deque(maxlen=600)
        self.snr_hist: deque[float] = deque(maxlen=600)
        self.user_stopped = False
        self.restart_lock = False
        self.asked_xtal = False

    # ------------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Static(id="status")
        with TabbedContent(initial="scan", id="tabs"):
            with TabPane("1 Scan", id="scan"):
                with Horizontal(classes="controls"):
                    yield Select(scan_choices(), value="1", allow_blank=False, type_to_search=False, id="band")
                    yield Button(" Start scan ", variant="success", id="start-scan")
                    yield Button(" Export ", id="export")
                    yield Checkbox("Hide IDs", id="hide")
                with Horizontal(id="progress-row"):
                    yield ProgressBar(total=100, show_eta=False, id="progress")
                    yield Static("", id="scan-status")
                yield DataTable(id="cells", cursor_type="row", zebra_stripes=True)
                yield Static("[dim]Enter or [b]l[/b]: lock on the cell · click a column to sort · "
                             "[b]h[/b]: hide cell ID and area code (they reveal where you are)[/dim]", classes="hint")
            with TabPane("2 Signal", id="signal"):
                with Horizontal(classes="controls"):
                    yield Input(placeholder="MHz (2140.0)", id="lock-mhz", restrict=r"[0-9.]*")
                    yield Input(placeholder="PCI (optional)", id="lock-pci", restrict=r"[0-9]*")
                    yield Button("  Lock  ", variant="success", id="start-lock")
                    yield Button("  Stop  ", variant="error", id="stop-lock")
                    yield Checkbox("Restart after 10 min", value=True, id="auto-restart",
                                   tooltip="The board stops the meter after 10 minutes: start it again at once")
                with Horizontal(id="readouts"):
                    with Vertical(classes="readout"):
                        yield Label("Signal  dB (relative)", classes="readout-title")
                        yield Digits("--.-", id="sig-digits")
                    with Vertical(classes="readout"):
                        yield Label("SNR  dB", classes="readout-title")
                        yield Digits("--.-", id="snr-digits")
                    yield Static("", id="lock-stats")
                yield Static("", id="snr-bar")
                yield Label("Signal history", classes="spark-title")
                yield Sparkline([], id="sig-spark", summary_function=max)
                yield Label("SNR history", classes="spark-title")
                yield Sparkline([], id="snr-spark", summary_function=max)
                yield Static("Pick a cell in the Scan tab (Enter), or type its MHz and press Lock.", id="lock-status")
            with TabPane("3 Spectrum", id="spectrum"):
                with VerticalScroll(id="spectrum-scroll"):
                    yield Static("", id="spectrum-title")
                    yield Spectrum(id="spectrum-view")
                    yield Static(
                        "[dim]Bar height: signal (relative) · colour: SNR "
                        "[green]█ ≥10 dB[/] [yellow]█ 3–10 dB[/] [red]█ <3 dB[/] · "
                        "[magenta]▼[/] scan position · [b]━[/b] scanned · "
                        "[b]\\[[/b] / [b]][/b]: zoom on one range[/dim]", classes="hint")
            with TabPane("4 Board", id="board"):
                yield Static("", id="board-info")
                with Horizontal(classes="controls"):
                    yield Button("Selftest", variant="primary", id="selftest")
                    yield Button("Read crystal", id="read-xtal")
                    yield Button("Clear crystal…", variant="error", id="clear-xtal")
                    yield Button("Memory", id="heap")
                yield RichLog(id="board-log", wrap=True, markup=True)
            with TabPane("5 Console", id="console"):
                yield RichLog(id="console-log", max_lines=5000, wrap=False, markup=False, highlight=True)
                yield Input(placeholder="command, e.g. scan 1 · lock 2140.0 · xtal · selftest · heap", id="console-in")
        yield Footer()

    def w(self, selector, expect_type=None):
        """A widget of the main screen, also while a dialog is on top. NoMatches once the app is closing."""
        if not self.screen_stack:
            raise NoMatches(f"no screen (closing): {selector}")
        return self.screen_stack[0].query_one(selector, expect_type)

    def on_mount(self) -> None:
        """Table columns, the first refresh, the 0.5 s tick (scan progress, meter), and the link thread."""
        t = self.w("#cells", DataTable)
        for key, label in [("mhz", "MHz"), ("band", "Band"), ("pci", "PCI"), ("width", "Width"), ("ports", "Ports"),
                           ("signal", "Signal dB"), ("snr", "SNR dB"), ("plmn", "Operator"), ("tac", "TAC"),
                           ("cell_id", "Cell ID"), ("notes", "Notes")]:
            t.add_column(label, key=key)
        self.w("#sig-spark", Sparkline).data = []
        self.refresh_status()
        self.refresh_controls()
        self.refresh_board_info()
        self.set_interval(0.5, self.tick)
        t.focus()  # not the band picker: keys are shortcuts from the start
        self.link_worker()

    # ------------------------------------------------------------------ link
    @work(thread=True, exclusive=True, group="link")
    def link_worker(self) -> None:
        worker = get_current_worker()
        while not worker.is_cancelled:
            try:
                port = self.port_factory()
            except (OSError, ValueError) as e:
                self.call_from_thread(self.link_down, str(e))
                time.sleep(1.0)
                continue
            self.call_from_thread(self.link_up, port)
            splitter = p.LineSplitter()
            try:
                while not worker.is_cancelled:
                    data = port.read()
                    if data:
                        events = splitter.feed(data)
                        if events:
                            self.call_from_thread(self.handle_events, events)
            except OSError as e:
                self.call_from_thread(self.link_down, str(e))
            finally:
                try:
                    port.close()
                except OSError:
                    pass
            time.sleep(0.4)

    def link_up(self, port) -> None:
        try:
            self._link_up(port)
        except NoMatches:
            pass  # closing

    def _link_up(self, port) -> None:
        self.port, self.port_name = port, getattr(port, "path", "port")
        self.state, self.link_note = "unknown", ""
        self.asked_xtal = False
        self.log_console(f"── connected to {self.port_name}", "green")
        self.refresh_status()
        self.refresh_controls()
        self.set_timer(0.3, self.poke)

    def poke(self) -> None:
        """A bare Enter: the idle shell answers with a prompt (a running lock would stop: harmless)."""
        if self.state == "unknown":
            self.write(b"\r")

    def link_down(self, why: str) -> None:
        try:
            self._link_down(why)
        except NoMatches:
            pass  # closing

    def _link_down(self, why: str) -> None:
        was = self.port is not None
        self.port, self.state = None, "offline"
        self.link_note = why
        if was:
            self.log_console(f"── disconnected: {why}", "red")
        self.refresh_status()
        self.refresh_controls()

    def write(self, data: bytes) -> bool:
        if self.port is None:
            return False
        try:
            self.port.write(data)
            return True
        except OSError as e:
            self.notify(f"Could not write to the board: {e}", severity="error")
            return False

    def send(self, cmd: str, state: str) -> bool:
        if self.state != "idle":
            what = {"scan": "a scan is running (it can't be interrupted)", "lock": "the signal meter is running",
                    "busy": "the board is busy", "offline": "no board connected"}.get(self.state, "the board is not ready")
            self.notify(f"Not now: {what}.", severity="warning")
            return False
        if not self.write(cmd.encode() + b"\r"):
            return False
        self.state = state
        self.refresh_status()
        self.refresh_controls()
        return True

    # ------------------------------------------------------------------ events from the board
    def handle_events(self, events: list[p.Event]) -> None:
        try:
            for ev in events:
                self.handle(ev)
            self.refresh_status()
            self.refresh_controls()
        except NoMatches:
            if self.is_running and self.screen_stack and self.screen_stack[0].is_mounted:
                raise  # a real bug; else the app is closing and its widgets are gone

    def handle(self, ev: p.Event) -> None:
        if not (isinstance(ev, p.Prompt) and not ev.echo):
            self.log_console(ev.line, self.console_style(ev))
        if isinstance(ev, p.Prompt):
            if not ev.echo:
                self.board_idle()
        elif isinstance(ev, p.Boot):
            if self.state in ("idle", "scan", "lock", "busy"):  # not when it was just plugged in
                self.notify("The board reset.", severity="warning")
            self.state = "booting"
        elif isinstance(ev, p.Banner):
            self.firmware = f"{ev.stamp} · ESP-IDF {ev.idf} · {ev.mode}"
            self.refresh_board_info()
        elif isinstance(ev, p.Ready):
            if "not measured" not in ev.note:
                self.crystal, self.crystal_note = ev.ppb, ev.note
            self.refresh_board_info()
        elif isinstance(ev, (p.ScanRange, p.ScanCellFound, p.ScanProgress, p.ScanCrystal, p.ScanDone, p.ScanError,
                             p.TableRow, p.CellJson, p.Crystal, p.CrystalRejected)):
            self.handle_scan(ev)
        elif isinstance(ev, (p.LockStart, p.LockReading, p.LockNoCell, p.LockImage, p.LockStopped, p.LockError)):
            self.handle_lock(ev)
        elif isinstance(ev, p.Xtal):
            self.crystal, self.crystal_note = ev.ppb, "stored" if ev.ppb is not None else ""
            self.board_log(ev.line)
            self.refresh_board_info()
        elif isinstance(ev, p.XtalCleared):
            if ev.ok:
                self.crystal, self.crystal_note = None, ""
            self.board_log(ev.line, "green" if ev.ok else "red")
            self.refresh_board_info()
        elif isinstance(ev, p.Selftest):
            ok = ev.wrong == 0 and ev.phantoms == 0
            self.board_log(f"{'PASS' if ok else 'FAIL'}  {ev.line}", "green" if ok else "red")
            self.notify("Selftest passed: the radio and the cell search work." if ok else
                        "Selftest found errors: see the Board tab.", severity="information" if ok else "error")
        elif isinstance(ev, p.SelftestBad):
            self.board_log(ev.line, "red")
        elif isinstance(ev, p.Heap):
            self.board_log(f"memory: {ev.free:,} bytes free (lowest {ev.min_free:,}), "
                           f"stack unused {ev.stack_unused:,} bytes")

    def board_idle(self) -> None:
        was = self.state
        self.state = "idle"
        if was == "scan" or self.plan:
            self.finish_scan()
        if was == "lock" or self.lock_khz is not None:
            self.lock_t0 = 0.0
            if self.restart_lock and self.lock_khz is not None:
                self.restart_lock = False
                self.set_timer(0.2, self.start_lock)
                return
        if self.crystal is None and not self.asked_xtal:
            self.asked_xtal = True
            self.send("xtal", "busy")

    # ------------------------------------------------------------------ scan
    def action_scan(self) -> None:
        """Start the scan picked in the band list. Cells of other bands from earlier scans stay in the table."""
        choice = str(self.w("#band", Select).value)
        plan = plan_for(choice)
        if not self.send("scan" if choice == "all" else f"scan {choice}", "scan"):
            return
        self.plan, self.range_idx = plan, -1
        self.start_scan_clock()
        # this scan's ranges get fresh results; other bands' cells stay
        for k in [k for k, c in self.cells.items() if any(lo <= self.cell_khz(c) <= hi for lo, hi in plan)]:
            del self.cells[k]
        self.rebuild_table()
        self.w("#progress", ProgressBar).update(progress=0)
        self.refresh_scan_status()

    def handle_scan(self, ev: p.Event) -> None:
        if self.state in ("unknown", "idle", "booting") and isinstance(ev, (p.ScanRange, p.ScanProgress,
                                                                            p.ScanCellFound)):
            self.state = "scan"  # joined a scan that was already running
            if not self.plan:
                self.scan_t0 = time.monotonic()
        if isinstance(ev, p.ScanRange):
            if not self.plan or not any(r == (ev.lo_khz, ev.hi_khz) for r in self.plan):
                self.plan = [(ev.lo_khz, ev.hi_khz)]
            self.range_idx = self.plan.index((ev.lo_khz, ev.hi_khz))
            self.set_cursor(ev.lo_khz)
        elif isinstance(ev, p.ScanProgress):
            self.set_cursor(ev.khz)
            el = time.monotonic() - self.scan_t0
            if self.plan and self.range_idx >= 0 and el > 3:
                # the board's own pace, trusted more as it covers more points: early on it is noisy (on a real
                # all-band scan the first minutes ran at 0.28 s/point, the whole scan at 0.33)
                done = self.points_done(ev.khz)
                k = self.PRIOR_POINTS
                self.rate = (self.prior_rate * k + el) / (k + done)
        elif isinstance(ev, p.ScanCellFound):
            # the details come at the end of the scan: show the cell now, provisionally. The firmware may report a
            # cell again at a nearer raster point (within 300 kHz): that one replaces it.
            again = [k for k, c in self.cells.items()
                     if c.get("_pending") and int(c["pci"]) == ev.pci and abs(self.cell_khz(c) - ev.khz) <= 300]
            for k in again:
                del self.cells[k]
            if not again:
                self.found_this_scan += 1
            self.cells[cell_key(ev.khz, ev.pci)] = {"mhz": float(p.mhz(ev.khz)), "band": p.scan_band(ev.khz),
                                                    "pci": ev.pci, "_pending": True, "_no_mib": ev.no_mib}
            self.rebuild_table()
            self.set_cursor(ev.khz)
            self.notify(f"Cell at {p.mhz(ev.khz)} MHz, PCI {ev.pci}" + (" (weak: no MIB)" if ev.no_mib else ""),
                        timeout=4)
        elif isinstance(ev, p.ScanDone):
            self.scan_done_cells = ev.cells
            if self.plan:
                self.set_cursor(self.plan[-1][1])
            self.notify(f"Scan done: {ev.cells} cell{'s' if ev.cells != 1 else ''} in {fmt_duration(ev.seconds)}.",
                        timeout=6)
        elif isinstance(ev, p.ScanError):
            self.notify(ev.message, severity="error")
        elif isinstance(ev, p.TableRow):
            self.details[cell_key(ev.khz, ev.pci)] = ev.details
        elif isinstance(ev, p.CellJson):
            c = ev.cell
            k = cell_key(self.cell_khz(c), int(c["pci"]))
            c["_details"] = self.details.get(k, "")
            c["_seen"] = datetime.now().isoformat(timespec="seconds")
            self.cells[k] = c
            self.rebuild_table()
        elif isinstance(ev, p.Crystal):
            self.crystal_this_scan = True
            self.crystal = ev.stored_ppb if ev.stored_ppb is not None else ev.ppb
            self.crystal_note = f"measured on {p.mhz(ev.khz)} MHz PCI {ev.pci}, {ev.outcome}"
            self.refresh_board_info()
        elif isinstance(ev, p.CrystalRejected):
            self.crystal_this_scan = True
            self.notify(ev.line, severity="warning")
        self.refresh_scan_status()

    PRIOR_POINTS = 600  # the prior rate counts as this many measured points

    def start_scan_clock(self) -> None:
        self.scan_t0, self.cursor, self.found_this_scan = time.monotonic(), None, 0
        # until the crystal is known the firmware searches a wide offset: about twice as slow
        self.prior_rate = p.SECONDS_PER_POINT if self.crystal is not None else p.SECONDS_PER_POINT_WIDE
        self.rate = self.prior_rate
        self.scan_done_cells, self.crystal_this_scan = None, False

    def points_done(self, khz: int) -> int:
        done = sum(p.points(lo, hi) for lo, hi in self.plan[:self.range_idx])
        return done + p.points(self.plan[self.range_idx][0], khz)

    @staticmethod
    def cell_khz(c: dict) -> int:
        return round(float(c["mhz"]) * 10) * 100

    def set_cursor(self, khz: int) -> None:
        self.cursor = (khz, time.monotonic())
        lo = self.plan[self.range_idx][0] if self.plan and self.range_idx >= 0 else khz
        self.mark_scanned(lo, khz)

    def mark_scanned(self, lo: int, hi: int) -> None:
        merged: list[tuple[int, int]] = []
        for a, b in sorted(self.scanned + [(lo, hi)]):
            if merged and a <= merged[-1][1] + 100:
                merged[-1] = (merged[-1][0], max(merged[-1][1], b))
            else:
                merged.append((a, b))
        self.scanned = merged

    def estimated_cursor(self) -> int | None:
        """The board reports every 10 MHz: in between, move on at the usual rate (never past the next report)."""
        if self.cursor is None:
            return None
        khz, t = self.cursor
        if self.state != "scan" or not self.plan or self.range_idx < 0:
            return khz
        step = int((time.monotonic() - t) / self.rate) * 100
        return min(khz + min(step, 9900), self.plan[self.range_idx][1])

    def scan_fraction(self) -> float:
        if not self.plan or self.range_idx < 0:
            return 0.0
        total = sum(p.points(lo, hi) for lo, hi in self.plan)
        cur = self.estimated_cursor() or self.plan[self.range_idx][0]
        return min(1.0, self.points_done(cur) / total)

    def finish_scan(self) -> None:
        """Back at the prompt after a scan: drop unconfirmed cells, mark the plan scanned, reset the progress."""
        stale = [k for k, c in self.cells.items() if c.get("_pending")]
        for k in stale:
            del self.cells[k]
        if stale:
            self.rebuild_table()
        if self.plan:
            for lo, hi in self.plan:
                self.mark_scanned(lo, hi)
        self.plan, self.range_idx, self.cursor = [], -1, None
        if self.scan_done_cells and not self.crystal_this_scan and self.crystal is None:
            # the board measures the crystal on the strongest cell with a clear MIB; when none is clear enough it
            # stores nothing and says nothing
            msg = ("Cells found, but none clear enough to measure the crystal: scans stay slower and frequencies "
                   "read a few kHz off. A better antenna or a spot nearer a window helps.")
            self.notify(msg, severity="warning", timeout=10)
            self.board_log(msg, "yellow")
        self.scan_done_cells = None
        self.w("#progress", ProgressBar).update(progress=100 if self.cells else 0)
        self.refresh_scan_status()
        self.refresh_spectrum()

    def refresh_scan_status(self) -> None:
        st = self.w("#scan-status", Static)
        if self.state == "scan" and self.plan:
            f = self.scan_fraction()
            el = time.monotonic() - self.scan_t0
            left = (1 - f) * sum(p.points(a, b) for a, b in self.plan) * self.rate
            if self.found_this_scan:
                left += p.SCAN_FINISH_SECONDS  # the board measures the crystal on a cell after the last point
            cur = self.estimated_cursor()
            st.update(f"[b]{p.mhz(cur) if cur else '…'} MHz[/b]  ·  {self.found_this_scan} found  ·  "
                      f"{fmt_duration(el)} elapsed, ~{fmt_duration(left)} left")
            self.w("#progress", ProgressBar).update(progress=round(f * 100))
        else:
            n = len(self.cells)
            slow = ("  ·  [dim]crystal not measured: scans run about half speed[/dim]"
                    if self.crystal is None and self.state != "offline" else "")
            st.update(f"{n} cell{'s' if n != 1 else ''} known" + ("  ·  [b]IDs hidden[/b]" if self.hide_ids else "")
                      + slow)
        self.refresh_spectrum()

    # cell table
    def row_for(self, c: dict) -> list:
        """A table row for a cell (JSON fields, or a provisional cell found mid-scan); IDs masked when hidden."""
        if c.get("_pending"):
            note = "weak: no MIB" if c.get("_no_mib") else "measuring… details at the end of the scan"
            return [Text(f"{float(c['mhz']):.1f}", style="bold"), str(c["band"]), str(c["pci"]),
                    "…", "…", "…", "…", "…", "…", "…", Text(note, style="italic dim")]
        sig, snr = float(c["signal_db"]), float(c["snr_db"])
        prb = c.get("prb")
        width = "-" if not prb else f"{1.4 if prb == 6 else prb / 5:g} MHz"
        plmn = " ".join(x.replace("-", "/") for x in c.get("plmn", [])) or "-"
        tac = str(c["tac"]) if "tac" in c else "-"
        cid = str(c["cell_id"]) if "cell_id" in c else "-"
        if self.hide_ids:
            tac = "•••" if tac != "-" else tac
            cid = "•••" if cid != "-" else cid
        notes = "barred" if c.get("barred") else ("" if "plmn" in c else c.get("_details", ""))
        if c.get("duplex") == "TDD":
            notes = notes or "TDD"
        return [
            Text(f"{float(c['mhz']):.1f}", style="bold"), str(c["band"]), str(c["pci"]), width,
            str(c.get("ports", "-")), Text(f"{sig:.1f}", justify="right"),
            Text(f"{snr:.1f}", style=snr_style(snr), justify="right"), plmn, tac, cid, Text(notes, style="dim"),
        ]

    SORT_KEYS = {
        "mhz": lambda c: float(c["mhz"]), "band": lambda c: int(c["band"]), "pci": lambda c: int(c["pci"]),
        "width": lambda c: c.get("prb") or 0, "ports": lambda c: c.get("ports") or 0,
        "signal": lambda c: float(c.get("signal_db", -999)), "snr": lambda c: float(c.get("snr_db", -999)),
        "plmn": lambda c: " ".join(c.get("plmn", [])), "tac": lambda c: c.get("tac", -1),
        "cell_id": lambda c: c.get("cell_id", -1), "notes": lambda c: c.get("_details", ""),
    }

    def rebuild_table(self) -> None:
        """Redraw the table in the current sort order, keeping the selected row."""
        t = self.w("#cells", DataTable)
        keep = None
        if t.row_count and t.cursor_row >= 0:
            try:
                keep = t.coordinate_to_cell_key((t.cursor_row, 0)).row_key.value
            except Exception:
                keep = None
        t.clear()
        key = self.SORT_KEYS[self.sort_col]
        for k, c in sorted(self.cells.items(), key=lambda kv: key(kv[1]), reverse=self.sort_rev):
            t.add_row(*self.row_for(c), key=k)
        if keep and keep in self.cells:
            t.move_cursor(row=t.get_row_index(keep))
        self.refresh_spectrum()

    @on(DataTable.HeaderSelected, "#cells")
    def sort_by(self, event: DataTable.HeaderSelected) -> None:
        col = str(event.column_key.value)
        self.sort_rev = not self.sort_rev if col == self.sort_col else col in ("signal", "snr")
        self.sort_col = col
        self.rebuild_table()

    def selected_cell(self) -> dict | None:
        t = self.w("#cells", DataTable)
        if not t.row_count:
            return None
        try:
            k = t.coordinate_to_cell_key((t.cursor_row, 0)).row_key.value
        except Exception:
            return None
        return self.cells.get(k)

    @on(DataTable.RowHighlighted, "#cells")
    def highlight(self, event: DataTable.RowHighlighted) -> None:
        c = self.cells.get(event.row_key.value) if event.row_key else None
        try:
            self.w(Spectrum).selected = (self.cell_khz(c), int(c["pci"])) if c else None
        except NoMatches:
            pass  # the table posts this while the app closes too

    @on(DataTable.RowSelected, "#cells")
    def row_selected(self, event: DataTable.RowSelected) -> None:
        self.action_lock_selected()

    def action_toggle_hide(self) -> None:
        self.w("#hide", Checkbox).value = not self.hide_ids

    @on(Checkbox.Changed, "#hide")
    def hide_changed(self, event: Checkbox.Changed) -> None:
        self.hide_ids = event.value
        self.rebuild_table()
        self.refresh_scan_status()
        self.refresh_status()

    def action_export(self) -> None:
        done = {k: c for k, c in self.cells.items() if not c.get("_pending")}
        if not done:
            self.notify("Nothing to export yet: run a scan first.", severity="warning")
            return
        self.export_dir.mkdir(parents=True, exist_ok=True)
        path = self.export_dir / f"scan-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
        with path.open("w") as f:
            for c in sorted(done.values(), key=lambda c: float(c["mhz"])):
                f.write(json.dumps({k: v for k, v in c.items() if not k.startswith("_") or k == "_seen"}) + "\n")
        self.notify(f"Saved {len(done)} cells to {path}\nIt includes cell IDs and area codes: "
                    "they reveal where you are.", timeout=8)

    # ------------------------------------------------------------------ lock / signal meter
    def action_lock_selected(self) -> None:
        c = self.selected_cell()
        if c is None:
            self.notify("No cell selected: run a scan, or type a frequency in the Signal tab.", severity="warning")
            return
        self.w("#lock-mhz", Input).value = f"{float(c['mhz']):.1f}"
        self.w("#lock-pci", Input).value = str(c["pci"])
        self.action_tab("signal")
        self.start_lock()

    def start_lock(self) -> None:
        """Start the signal meter on the Signal tab's MHz (and PCI, if given)."""
        mhz_text = self.w("#lock-mhz", Input).value.strip()
        pci_text = self.w("#lock-pci", Input).value.strip()
        try:
            khz = p.khz_of(mhz_text)
        except ValueError:
            self.notify("Type the cell's frequency in MHz, e.g. 2140.0", severity="warning")
            return
        if not 1840000 <= khz <= 2780000:
            self.notify("The radio tunes 1840–2780 MHz.", severity="warning")
            return
        cmd = f"lock {p.mhz(khz)}" + (f" {int(pci_text)}" if pci_text else "")
        if not self.send(cmd, "lock"):
            return
        new_target = (khz, int(pci_text) if pci_text else None) != (self.lock_khz, self.lock_pci)
        self.lock_khz, self.lock_pci = khz, int(pci_text) if pci_text else None
        if new_target:
            self.sig_hist.clear()
            self.snr_hist.clear()
        self.user_stopped = False
        self.lock_t0 = time.monotonic()
        self.w("#lock-status", Static).update(f"Locking on {p.mhz(khz)} MHz…")
        self.refresh_lock_view()

    def action_stop_lock(self) -> None:
        if self.state != "lock":
            return
        self.user_stopped = True
        self.restart_lock = False
        self.write(b"\r")  # any key stops the meter

    def handle_lock(self, ev: p.Event) -> None:
        status = self.w("#lock-status", Static)
        if isinstance(ev, p.LockStart):
            self.state = "lock"
            self.lock_khz = ev.khz
            if not self.lock_t0:
                self.lock_t0 = time.monotonic()
        elif isinstance(ev, p.LockReading):
            self.state = "lock"
            self.sig_hist.append(ev.signal_db)
            self.snr_hist.append(ev.snr_db)
            self.w("#sig-digits", Digits).update(f"{ev.signal_db:.1f}")
            self.w("#snr-digits", Digits).update(f"{ev.snr_db:.1f}")
            hint = ("  [dim](large: the crystal is not measured yet)[/dim]"
                    if self.crystal is None and abs(ev.offset_hz) > 3000 else "")
            status.update(f"[b]PCI {ev.pci}[/b] on {p.mhz(self.lock_khz) if self.lock_khz else '?'} MHz  ·  "
                          f"offset {ev.offset_hz:+d} Hz{hint}  ·  a reading about every second")
            self.last_reading = ev
        elif isinstance(ev, p.LockNoCell):
            status.update("[yellow]No cell here" + (" with this PCI" if ev.with_pci else "") +
                          "[/]: check the frequency, or move the antenna.")
            self.w("#sig-digits", Digits).update("--.-")
            self.w("#snr-digits", Digits).update("--.-")
        elif isinstance(ev, p.LockImage):
            status.update(f"[yellow]PCI {ev.pci} here is an image of a cell 16, 32 or 48 MHz away[/]")
        elif isinstance(ev, p.LockStopped):
            auto = self.w("#auto-restart", Checkbox).value
            if not self.user_stopped and auto:
                self.restart_lock = True
                status.update("The board's 10-minute limit: starting again…")
            else:
                status.update("Stopped.")
        elif isinstance(ev, p.LockError):
            status.update(f"[red]{ev.message}[/]")
        self.refresh_lock_view()

    def refresh_lock_view(self) -> None:
        self.w("#sig-spark", Sparkline).data = list(self.sig_hist)[-240:]
        self.w("#snr-spark", Sparkline).data = list(self.snr_hist)[-240:]
        bar = self.w("#snr-bar", Static)
        stats = self.w("#lock-stats", Static)
        if self.snr_hist:
            snr = self.snr_hist[-1]
            n = max(10, (bar.size.width or 60) - 14)
            k = round(max(0.0, min(20.0, snr)) / 20 * n)
            bar.update(Text.assemble(("SNR 0–20 dB ", "dim"), ("█" * k, snr_style(snr)), ("░" * (n - k), "dim")))
            sig = list(self.sig_hist)
            el = time.monotonic() - self.lock_t0 if self.lock_t0 else 0
            stats.update(
                f"[b]{len(sig)}[/b] readings{f'  ·  {fmt_duration(el)}' if el else ''}\n"
                f"signal  min {min(sig):.1f}  avg {statistics.fmean(sig):.1f}  max {max(sig):.1f}\n"
                f"SNR     min {min(self.snr_hist):.1f}  avg {statistics.fmean(self.snr_hist):.1f}  "
                f"max {max(self.snr_hist):.1f}\n"
                f"[dim]Move the antenna slowly: watch the SNR.[/dim]")
        else:
            bar.update(Text("SNR 0–20 dB ", style="dim"))
            stats.update("[dim]no readings yet[/dim]")

    # ------------------------------------------------------------------ board tab
    def refresh_board_info(self) -> None:
        xt = ("not measured yet: a scan that finds a cell measures it" if self.crystal is None
              else f"[b]{self.crystal} ppb[/b]" + (f" ({self.crystal_note})" if self.crystal_note else ""))
        self.w("#board-info", Static).update(
            f"Port      {self.port_name or '-'}\n"
            f"Firmware  {self.firmware or '-'}\n"
            f"Crystal   {xt}")
        if self.state != "scan":
            self.refresh_scan_status()  # its note about the crystal

    def board_log(self, text: str, style: str = "") -> None:
        stamp = datetime.now().strftime("%H:%M:%S")
        self.w("#board-log", RichLog).write(Text.assemble((stamp + "  ", "dim"), (text, style)))

    def ask_clear_xtal(self) -> None:
        def done(yes: bool | None) -> None:
            if yes:
                self.send("xtal clear", "busy")
        self.push_screen(Confirm("Forget the stored crystal value?\nThe next scan that finds a cell measures it "
                                 "again (scans are slower until then).", "Clear it"), done)

    # ------------------------------------------------------------------ console tab
    @staticmethod
    def console_style(ev: p.Event) -> str:
        if isinstance(ev, p.Prompt):
            return "bold cyan"
        if isinstance(ev, (p.Boot,)):
            return "magenta"
        if isinstance(ev, p.Log):
            return {"E": "red", "W": "yellow"}.get(ev.level, "dim")
        if isinstance(ev, (p.ScanError, p.LockError, p.SelftestBad)):
            return "red"
        if isinstance(ev, (p.CellJson,)):
            return "dim"
        return ""

    def log_console(self, line: str, style: str = "") -> None:
        self.w("#console-log", RichLog).write(Text(line, style=style))

    @on(Input.Submitted, "#console-in")
    def console_submit(self, event: Input.Submitted) -> None:
        cmd = event.value.strip()
        if not cmd:
            return
        w = cmd.split()
        state = {"scan": "scan", "lock": "lock"}.get(w[0], "busy")
        if state == "scan":
            choice = w[1] if len(w) == 2 and w[1].isdigit() and int(w[1]) in p.BAND_RANGES_KHZ else None
            self.plan = plan_for(choice) if choice else (list(p.ALL_RANGES_KHZ) if len(w) == 1 else [])
            self.range_idx = -1
            self.start_scan_clock()
        if self.send(cmd, state):
            event.input.value = ""
            if state == "lock" and len(w) >= 2:
                self.lock_khz, self.lock_t0 = p.khz_of(w[1]), time.monotonic()
        elif state == "scan":
            self.plan = []

    @on(Input.Submitted, "#lock-mhz, #lock-pci")
    def lock_submit(self) -> None:
        self.start_lock()

    # ------------------------------------------------------------------ buttons, actions
    @on(Button.Pressed)
    def button(self, event: Button.Pressed) -> None:
        bid = event.button.id
        if bid == "start-scan":
            self.action_scan()
        elif bid == "export":
            self.action_export()
        elif bid == "start-lock":
            self.start_lock()
        elif bid == "stop-lock":
            self.action_stop_lock()
        elif bid == "selftest":
            if self.send("selftest", "busy"):
                self.board_log("selftest running (under a minute)…", "dim")
        elif bid == "read-xtal":
            self.send("xtal", "busy")
        elif bid == "clear-xtal":
            self.ask_clear_xtal()
        elif bid == "heap":
            self.send("heap", "busy")

    def action_tab(self, tab: str) -> None:
        self.w(TabbedContent).active = tab  # TabActivated then focuses the tab's main control

    FOCUS = {"scan": "#cells", "signal": "#start-lock", "spectrum": "#spectrum-scroll", "board": "#selftest",
             "console": "#console-in"}

    @on(TabbedContent.TabActivated)
    def tab_activated(self, event: TabbedContent.TabActivated) -> None:
        """Each tab's main control gets the keys at once (Enter locks on the table's cell, ...). Only when the focus
        is not already in that tab: focusing a widget of a hidden tab would switch back to it."""
        if not self.screen_stack:
            return  # closing
        pane = event.pane
        if pane is None or pane.id not in self.FOCUS:
            return
        if self.focused is not None and pane in self.focused.ancestors_with_self:
            return
        target = self.w(self.FOCUS[pane.id])
        if pane.id == "signal" and target.disabled:
            target = self.w("#stop-lock") if not self.w("#stop-lock").disabled else self.w("#lock-mhz")
        if target.disabled:
            self.set_focus(None)
        else:
            target.focus()

    def action_leave_input(self) -> None:
        if isinstance(self.focused, Input):
            self.set_focus(None)

    def action_zoom(self, step: int) -> None:
        self.w(Spectrum).cycle_zoom(step)
        self.refresh_spectrum()

    def check_action(self, action: str, parameters: tuple) -> bool | None:
        # digits and letters type into the inputs; elsewhere they are shortcuts
        if isinstance(self.focused, Input) and action not in ("leave_input",):
            return False
        return True

    # ------------------------------------------------------------------ refresh
    def tick(self) -> None:
        try:
            self._tick()
        except NoMatches:
            pass  # closing

    def _tick(self) -> None:
        if self.state == "scan":
            self.refresh_scan_status()
        if self.state == "lock" and self.snr_hist:
            self.refresh_lock_view()

    def refresh_spectrum(self) -> None:
        sp = self.w(Spectrum)
        sp.set_data(list(self.cells.values()), list(self.scanned))
        sp.cursor_khz = self.estimated_cursor() if self.state == "scan" else None
        z = "all ranges" if sp.zoom < 0 else f"{p.mhz(p.ALL_RANGES_KHZ[sp.zoom][0])}–" \
                                               f"{p.mhz(p.ALL_RANGES_KHZ[sp.zoom][1])} MHz"
        n = len(self.cells)
        self.w("#spectrum-title", Static).update(
            f"[b]Spectrum[/b] · {z} · {n} cell{'s' if n != 1 else ''}"
            + ("  ·  [magenta]scanning…[/]" if self.state == "scan" else ""))

    def refresh_status(self) -> None:
        dot = {"offline": "[red]●[/]", "booting": "[magenta]●[/]"}.get(self.state, "[green]●[/]")
        what = {
            "offline": f"no board · {self.link_note}" if self.link_note else "no board",
            "unknown": "connecting…", "idle": "ready", "busy": "working…", "booting": "board is starting…",
            "scan": "scanning", "lock": f"signal meter on {p.mhz(self.lock_khz) if self.lock_khz else '?'} MHz",
        }[self.state]
        parts = [f"{dot} {self.port_name or 'NoModem'}", f"[b]{what}[/b]"]
        if self.state != "offline":
            parts.append(f"crystal {self.crystal} ppb" if self.crystal is not None else "crystal not measured")
        parts.append("[dim]receive only[/dim]")
        self.w("#status", Static).update("  ·  ".join(parts))

    # where the keys go when the focused button is disabled: never into a text box (keys there are not shortcuts)
    FALLBACK = {"start-scan": "#cells", "band": "#cells", "start-lock": "#stop-lock", "stop-lock": "#start-lock",
                "selftest": "#board-log", "read-xtal": "#board-log", "clear-xtal": "#board-log", "heap": "#board-log"}

    def refresh_controls(self) -> None:
        idle = self.state == "idle"
        focused = self.focused
        for bid in ("start-scan", "start-lock", "selftest", "read-xtal", "clear-xtal", "heap"):
            self.w(f"#{bid}", Button).disabled = not idle
        self.w("#stop-lock", Button).disabled = self.state != "lock"
        self.w("#band", Select).disabled = self.state == "scan"
        if focused is not None and focused.disabled and focused.id in self.FALLBACK:
            target = self.w(self.FALLBACK[focused.id])
            if target.disabled:
                self.set_focus(None)
            else:
                target.focus()


def make_port_factory(path: str | None) -> Callable[[], Port]:
    def factory() -> Port:
        if path:
            return Port(path)
        ports = find_ports()
        if not ports:
            raise FileNotFoundError("no board found: plug it into its USB port (often marked \"USB\")")
        last: OSError | None = None
        for candidate in ports:
            try:
                return Port(candidate)
            except PortBusy as e:
                last = e
        raise last or FileNotFoundError("no board found")
    return factory
