# SPDX-License-Identifier: AGPL-3.0-or-later
"""The parser against lines the board prints (README examples and a real ESP32-S3 session)."""
from nomodem_tui import protocol as p


def test_band_ranges_match_the_firmware():
    r = p.BAND_RANGES_KHZ
    assert r[1] == (2110000, 2170000)
    assert r[3] == (1840000, 1880000)  # the radio starts at 1840 MHz
    assert r[7] == (2620000, 2690000)
    assert r[2] == (1930000, 1990000)
    assert r[66] == (2170100, 2200000)
    assert 4 not in r and 23 not in r  # band 1 and 66 win scan_band() first
    assert p.points(*r[1]) == 601
    assert sum(p.points(lo, hi) for lo, hi in p.ALL_RANGES_KHZ) == 3005  # README: "3005 points"


def test_scan_lines():
    assert p.parse_line("scan: 2110.0 - 2200.0 MHz") == p.ScanRange("scan: 2110.0 - 2200.0 MHz", 2110000, 2200000)
    ev = p.parse_line("scan: cell at 1862.5 MHz PCI 214")
    assert isinstance(ev, p.ScanCellFound) and (ev.khz, ev.pci, ev.no_mib) == (1862500, 214, False)
    assert p.parse_line("scan: cell at 2145.0 MHz PCI 211 (no MIB)").no_mib
    assert p.parse_line("scan: crystal 9620 ppb from this cell; offset search now +-15 kHz").ppb == 9620
    ev = p.parse_line("scan: 2150.0 MHz, 3 cells")
    assert isinstance(ev, p.ScanProgress) and (ev.khz, ev.cells) == (2150000, 3)
    ev = p.parse_line("scan: 3005 points (0 not tunable), 4 cells, 455 s")
    assert isinstance(ev, p.ScanDone) and (ev.points, ev.cells, ev.seconds) == (3005, 4, 455)
    assert isinstance(p.parse_line("scan: band 4 is not an FDD band this radio reaches"), p.ScanError)


def test_table_rows_and_json():
    ev = p.parse_line("  2140.0    1   37  FDD   10 MHz      2                  -47.8       9.6  "
                      "PLMN 001/01 999/99 TAC 4321 cell 26113")
    assert isinstance(ev, p.TableRow) and (ev.khz, ev.pci) == (2140000, 37)
    assert ev.details == "PLMN 001/01 999/99 TAC 4321 cell 26113"
    ev = p.parse_line("  2145.0    1  211  FDD   10 MHz      2                  -55.2       4.1  no SIB1 (weak?)")
    assert ev.details == "no SIB1 (weak?)"
    ev = p.parse_line("  2600.0    7   12  TDD   -           -                  -60.0       1.0  TDD: not supported")
    assert isinstance(ev, p.TableRow) and ev.details == "TDD: not supported"
    assert isinstance(p.parse_line("   MHz   band  PCI  type  width   ports  signal (dB, relative)  SNR (dB)  details"),
                      p.TableHeader)
    ev = p.parse_line('JSON {"mhz":2140.0,"band":1,"pci":37,"duplex":"FDD","cp":"normal","signal_db":-47.8,'
                      '"snr_db":9.6,"prb":50,"ports":2,"offset_hz":-35,"xtal_ppb":9636,"plmn":["001-01","999-99"],'
                      '"tac":4321,"cell_id":26113,"barred":false}')
    assert isinstance(ev, p.CellJson) and ev.cell["tac"] == 4321 and ev.cell["plmn"] == ["001-01", "999-99"]
    assert isinstance(p.parse_line("JSON {broken"), p.Other)


def test_crystal_lines():
    ev = p.parse_line("crystal: 9617 ppb (cell at 2140.0 MHz, PCI 37), stored")
    assert isinstance(ev, p.Crystal) and (ev.ppb, ev.outcome, ev.stored_ppb) == (9617, "stored", 9617)
    ev = p.parse_line("crystal: 9617 ppb (cell at 2140.0 MHz, PCI 37), stored 9600 ppb is within 1000 ppb: kept")
    assert (ev.outcome, ev.stored_ppb) == ("kept", 9600)
    ev = p.parse_line("crystal: 9617 ppb (cell at 2140.0 MHz, PCI 37), NOT stored (NVS error)")
    assert ev.outcome == "not stored"
    assert p.parse_line("xtal: 9617 ppb (stored)").ppb == 9617
    assert p.parse_line("xtal: nothing stored yet; a scan that finds a cell measures it").ppb is None
    assert p.parse_line("xtal: cleared; the next scan measures it again").ok


def test_lock_lines():
    ev = p.parse_line("lock: 2140.0 MHz, a line about every second; any key stops")
    assert isinstance(ev, p.LockStart) and ev.khz == 2140000
    ev = p.parse_line("lock: PCI  37 signal  -47.9 dB (relative) SNR   9.4 dB [#########...........] offset    +12 Hz")
    assert isinstance(ev, p.LockReading)
    assert (ev.pci, ev.signal_db, ev.snr_db, ev.offset_hz) == (37, -47.9, 9.4, 12)
    ev = p.parse_line("lock: PCI 402 signal -101.5 dB (relative) SNR  -2.0 dB [....................] offset   -350 Hz")
    assert (ev.signal_db, ev.snr_db, ev.offset_hz) == (-101.5, -2.0, -350)
    assert isinstance(p.parse_line("lock: no cell"), p.LockNoCell)
    assert p.parse_line("lock: no cell with this PCI").with_pci
    assert isinstance(p.parse_line("lock: PCI  37 here is an image of a cell 16, 32 or 48 MHz away"), p.LockImage)
    assert isinstance(p.parse_line("lock: stopped"), p.LockStopped)
    assert isinstance(p.parse_line("lock: 1000000 kHz is out of the radio's range"), p.LockError)


def test_board_lines_from_a_real_session():
    ev = p.parse_line("selftest: 30 cells, 0 wrong; noise only: 0 phantoms of 10; per burst: search 41 ms, "
                      "identify 534 ms")
    assert isinstance(ev, p.Selftest) and (ev.cells, ev.wrong, ev.phantoms, ev.identify_ms) == (30, 0, 0, 534)
    ev = p.parse_line("cell_scan c47d28d62d4e idf v6.1.1-dirty reset=11 (receive only)")
    assert isinstance(ev, p.Banner) and ev.stamp == "c47d28d62d4e" and ev.reset_reason == 11
    ev = p.parse_line("cell_scan: ready; crystal 0 ppb (not measured yet). Commands: scan [band | from to], ...")
    assert isinstance(ev, p.Ready) and ev.note == "not measured yet"
    ev = p.parse_line("heap int_free=25992 int_min=23044 stack_unused=11388")
    assert isinstance(ev, p.Heap) and ev.free == 25992
    assert isinstance(p.parse_line("ESP-ROM:esp32s3-20210327"), p.Boot)
    assert isinstance(p.parse_line("E (119) esp_timer: Task is already initialized"), p.Log)


def test_splitter_reports_the_prompt_once_and_the_echo():
    s = p.LineSplitter()
    evs = s.feed(b"cell_scan: ready; crystal 0 ppb (not measured yet).\r\nlte> ")
    assert [type(e) for e in evs] == [p.Ready, p.Prompt] and evs[1].echo == ""
    assert s.feed(b"") == []  # still the same prompt: not reported again
    evs = s.feed(b"xt")
    assert evs == []
    evs = s.feed(b"al\r\nxtal: nothing stored yet; a scan that finds a cell measures it\r\nlte> ")
    assert [type(e) for e in evs] == [p.Prompt, p.Xtal, p.Prompt]
    assert evs[0].echo == "xtal" and evs[2].echo == ""
    # a bare Enter at the prompt: one new idle prompt, no echo event
    evs = s.feed(b"\r\nlte> ")
    assert [(type(e), e.echo) for e in evs] == [(p.Prompt, "")]


def test_splitter_handles_split_lines():
    s = p.LineSplitter()
    line = b"lock: PCI  37 signal  -47.9 dB (relative) SNR   9.4 dB [#########...........] offset    +12 Hz\r\n"
    evs = []
    for i in range(0, len(line), 7):
        evs += s.feed(line[i:i + 7])
    assert len(evs) == 1 and isinstance(evs[0], p.LockReading)


def test_fake_board_speaks_the_same_language():
    """The simulator's output goes through the same parser: no Other lines from the scan path."""
    import time
    from nomodem_tui.fake_board import FakeBoard

    b = FakeBoard(speed=400, seed=1)
    s = p.LineSplitter()
    evs: list[p.Event] = []

    def until_prompt(limit=20.0):
        end = time.time() + limit
        while time.time() < end:
            new = s.feed(b.read())
            evs.extend(new)
            if any(isinstance(e, p.Prompt) and not e.echo for e in new):
                return
        raise AssertionError("no prompt")

    until_prompt()
    b.write(b"scan 1\r")
    until_prompt()
    kinds = {type(e) for e in evs}
    assert {p.ScanRange, p.ScanCellFound, p.ScanDone, p.TableRow, p.CellJson, p.Crystal} <= kinds
    others = [e.line for e in evs if isinstance(e, p.Other)]
    assert others == [], others
    cells = [e.cell for e in evs if isinstance(e, p.CellJson)]
    assert sorted(c["pci"] for c in cells) == [37, 211]
