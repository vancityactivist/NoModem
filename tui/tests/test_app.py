# SPDX-License-Identifier: AGPL-3.0-or-later
"""The whole app against the simulated board, driven like a person would (Textual's pilot)."""
import asyncio
import json

import pytest

from textual.widgets import Button, DataTable, Input, TabbedContent

from nomodem_tui.app import NoModemApp
from nomodem_tui.fake_board import FakeBoard


def make_app(tmp_path, speed=300, lock_readings=100_000):
    return NoModemApp(lambda: FakeBoard(speed=speed, seed=2, lock_readings=lock_readings), export_dir=tmp_path)


async def wait_for(pilot, cond, limit=15.0):
    for _ in range(int(limit / 0.05)):
        if cond():
            return
        await pilot.pause(0.05)
    raise AssertionError("timed out")


async def test_connects_reads_crystal_and_goes_idle(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        assert app.firmware.startswith("demo")
        assert not app.query_one("#start-scan", Button).disabled


async def test_scan_fills_table_and_spectrum_then_lock(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        await pilot.pause(0.2)
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.click("#start-scan")  # band 1 by default
        await wait_for(pilot, lambda: app.state == "scan")
        assert app.query_one("#start-scan", Button).disabled
        await wait_for(pilot, lambda: app.state == "idle" and len(app.cells) == 2)
        table = app.query_one("#cells", DataTable)
        assert table.row_count == 2
        assert app.crystal == 9617
        assert (2110000, 2170000) in app.scanned
        # the spectrum draws both cells' PCIs
        spectrum_text = app.query_one("#spectrum-view").render().plain
        assert "37" in spectrum_text and "211" in spectrum_text

        # hide IDs masks TAC and cell ID
        app.query_one("#cells").focus()
        await pilot.press("h")
        row = [str(c) for c in table.get_row("2140000-37")]
        assert "•••" in row and "26113" not in row

        # export
        await pilot.press("e")
        files = list(tmp_path.glob("scan-*.jsonl"))
        assert len(files) == 1
        assert {json.loads(l)["pci"] for l in files[0].read_text().splitlines()} == {37, 211}

        # Enter on the first row locks on it
        table.move_cursor(row=0)
        await pilot.press("enter")
        assert app.query_one(TabbedContent).active == "signal"
        await wait_for(pilot, lambda: len(app.snr_hist) >= 3 and app.state == "lock")
        await pilot.click("#stop-lock")
        await wait_for(pilot, lambda: app.state == "idle")
        assert "Stopped" in str(app.query_one("#lock-status").render())


async def test_typing_in_inputs_is_not_a_shortcut(tmp_path):
    app = make_app(tmp_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.press("2")
        assert app.query_one(TabbedContent).active == "signal"
        app.query_one("#lock-mhz", Input).focus()
        await pilot.press("2", "1", "4", "5", ".", "0", "q", "s")
        assert app.query_one("#lock-mhz", Input).value == "2145.0"  # q and s ignored by restrict, not quit/scan
        assert app.is_running and app.state == "idle"
        app.query_one("#console-in", Input).focus()
        await pilot.press("q", "s")
        assert app.query_one("#console-in", Input).value == "qs"
        assert app.is_running


async def test_console_command_and_busy_guard(tmp_path):
    app = make_app(tmp_path, speed=1)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        await pilot.pause(0.2)
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.press("5")
        assert app.query_one(TabbedContent).active == "console"
        inp = app.query_one("#console-in", Input)
        inp.focus()
        inp.value = "selftest"
        await pilot.press("enter")
        assert app.state == "busy"
        assert app.send("heap", "busy") is False  # one command at a time
        await wait_for(pilot, lambda: app.state == "idle")


async def test_lock_starts_again_after_the_firmware_limit(tmp_path):
    app = make_app(tmp_path, lock_readings=5)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        await pilot.pause(0.2)
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.press("2")
        assert app.query_one(TabbedContent).active == "signal"
        app.w("#lock-mhz", Input).value = "2140.0"
        await pilot.click("#start-lock")
        await wait_for(pilot, lambda: len(app.snr_hist) >= 12)  # more than one run of 5: it started again
        assert app.lock_khz == 2140000
        await pilot.click("#stop-lock")
        await wait_for(pilot, lambda: app.state == "idle")


async def test_reconnects_after_the_board_goes_away(tmp_path):
    boards = []

    def factory():
        b = FakeBoard(speed=300)
        boards.append(b)
        return b

    app = NoModemApp(factory, export_dir=tmp_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle")
        boards[0].close()  # read() now raises OSError, like an unplugged board
        await wait_for(pilot, lambda: len(boards) == 2 and app.state == "idle")


async def test_keys_after_stop_are_shortcuts_not_typing(tmp_path):
    """Stop disables itself: the focus must not fall into the MHz box, or the next keys overwrite the frequency."""
    app = make_app(tmp_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        await pilot.pause(0.2)
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.press("2")
        app.w("#lock-mhz", Input).value = "2140.0"
        await pilot.click("#start-lock")
        await wait_for(pilot, lambda: app.state == "lock" and len(app.snr_hist) >= 2)
        await pilot.click("#stop-lock")
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.pause(0.1)
        assert not isinstance(app.focused, Input)
        await pilot.press("4")
        assert app.query_one(TabbedContent).active == "board"
        assert app.w("#lock-mhz", Input).value == "2140.0"


async def test_says_when_the_cells_are_too_weak_for_the_crystal(tmp_path):
    """Seen on a real board: weak cells, no crystal line after the scan. The TUI must say why it is still unknown."""
    app = NoModemApp(lambda: FakeBoard(speed=300, seed=2, measure_crystal=False), export_dir=tmp_path)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        await pilot.pause(0.2)
        await wait_for(pilot, lambda: app.state == "idle")
        await pilot.click("#start-scan")
        await wait_for(pilot, lambda: app.state == "scan")
        await wait_for(pilot, lambda: app.state == "idle" and len(app.cells) == 2)
        assert app.crystal is None
        assert any("none clear enough to measure the crystal" in n.message for n in app._notifications)


async def test_time_left_starts_from_the_slow_rate_without_a_crystal(tmp_path):
    app = make_app(tmp_path, speed=1)
    async with app.run_test(size=(140, 45)) as pilot:
        await wait_for(pilot, lambda: app.state == "idle" and app.asked_xtal)
        await pilot.pause(0.2)
        await wait_for(pilot, lambda: app.state == "idle")
        assert app.crystal is None
        await pilot.click("#start-scan")  # band 1: 601 points
        await wait_for(pilot, lambda: app.state == "scan")
        assert app.rate == pytest.approx(0.326)
        assert "~3:" in str(app.w("#scan-status").render())  # 601 x 0.326 s = 3:16 (no cell found yet)
