# NoModem TUI

A terminal front end for the NoModem cell scanner (`apps/cell_scan`): a cell table, a live signal meter for placing
the antenna, and a spectrum view of everything the radio reaches.

It types the same console commands you would (`scan`, `lock`, `xtal`, `selftest`, `heap`) and reads the replies, so
the firmware needs no change. Like the scanner, it is **receive only**: there is no command in it that transmits.

<p align="center"><img src="docs/scan.png" alt="The Scan tab: a sortable table of four cells after a scan" width="720"></p>

<sub>Screenshots from `--demo`: a simulated board with made-up cells (test network 001/01).</sub>

## Contents

- [Quick start](#quick-start)
- [What you need](#what-you-need)
- [The tabs](#the-tabs)
- [Keys](#keys)
- [Good to know](#good-to-know)
- [Troubleshooting](#troubleshooting)
- [Exported scans](#exported-scans)
- [How it works](#how-it-works)
- [Development](#development)

## Quick start

1. Flash the scanner on the board (see the main [README](../README.md#try-it-in-5-minutes)) and plug it into its
   native USB port (often marked "USB").
2. Close anything else that has the port open (`idf.py monitor`, `screen`).
3. Run:

```sh
cd tui
uv run nomodem-tui            # finds the board by itself
uv run nomodem-tui --demo     # no board? a simulated one
```

Then press **`s`** to scan band 1, wait for the table, select a cell and press **Enter** to watch its signal.

## What you need

- **Python 3.10 or newer** and [uv](https://docs.astral.sh/uv/), which installs the one dependency
  ([Textual](https://textual.textualize.io/)) on the first run. Without uv:

  ```sh
  cd tui
  python3 -m venv .venv
  .venv/bin/pip install -e .
  .venv/bin/nomodem-tui
  ```

- **macOS or Linux.** The board is found as `/dev/cu.usbmodem*` (macOS) or `/dev/serial/by-id/*Espressif*`,
  `/dev/ttyACM*` (Linux). Windows is not supported (the port code uses POSIX termios).
- **A terminal at least 100 × 30**; bigger shows more of the spectrum and taller history graphs. Mouse clicks work in most terminals.

Options:

| Option | What |
|---|---|
| `--port PATH` | Use this port instead of finding one, e.g. `--port /dev/cu.usbmodem1101`. |
| `--demo` | No board: a simulated one with four made-up cells. Everything works, nothing is real. |
| `--speed N` | With `--demo`: run the simulation N times faster (`--speed 20` makes a full scan take ~25 s). |

## The tabs

The bar at the top always shows the port, what the board is doing (ready, scanning, signal meter, ...) and the
crystal value.

### 1 Scan

Pick **all bands** (1840-2690 MHz, about 8 minutes) or **one band** (band 1: about 1.5 minutes) and press **Start
scan** (or `s`). The progress bar and the line beside it show the frequency being scanned, the cells found so far and
the time left.

- Cells appear in the table **as soon as they are found**, marked "measuring…"; their details (width, signal, SNR,
  operator, area code, cell ID) arrive at the end of the scan, when the firmware prints them.
- A new scan replaces the cells of the bands it covers; cells of other bands stay. So you can scan band 1, then band
  3, and keep both.
- **Click a column** to sort (click again to reverse). Signal and SNR sort strongest first.
- **Hide IDs** (`h`) masks the area code (TAC) and cell ID, for screenshots: together with the operator they point to
  the towers around you.
- **Export** (`e`) saves the cells to a file: see [Exported scans](#exported-scans).

Columns: MHz, band, PCI (physical cell ID, 0-503), width (bandwidth), ports (antenna ports), signal (relative dB:
compare cells with each other, not with a phone's dBm), SNR (dB), operator (MCC/MNC), TAC, cell ID, notes (why some
details are missing: "10 MHz cells only for now", "no SIB1 (weak?)", ...).

### 2 Signal

<p align="center"><img src="docs/signal.png" alt="The Signal tab: signal and SNR readouts, an SNR bar and history graphs" width="720"></p>

The signal meter: the board measures one cell every second. Select a cell in the Scan tab and press **Enter** (or
`l`), or type a frequency in MHz (and a PCI, to pick one cell where several share a frequency) and press **Lock**.

- Big readouts of the last signal and SNR, an SNR bar (0-20 dB), and the history of both.
- Readings, elapsed time, and min / average / max since you started.
- Move the antenna slowly and watch the SNR: higher is better (10 dB or more is a good signal for this scanner).
- **Stop** (or `x`) ends it. The firmware stops by itself after 10 minutes; with **Restart after 10 min** ticked
  the TUI starts it again at once, and the history continues.
- "No cell here" means nothing was heard at this frequency (or not that PCI); "an image of a cell 16, 32 or 48 MHz
  away" means what is heard is a reflection of a stronger cell elsewhere, not a cell at this frequency.

### 3 Spectrum

<p align="center"><img src="docs/spectrum.png" alt="The Spectrum tab: bars for the cells across the five frequency ranges" width="720"></p>

The five ranges the radio reaches, side by side (the axis is broken between them, `┊`), with the bands named above.

- A **bar** per cell: its height is the signal (relative to the other cells), its colour the SNR: green 10 dB or more,
  yellow 3-10 dB, red below 3. Grey: found, not measured yet (during a scan).
- The **cyan** bar and the highlighted PCI are the cell selected in the Scan tab.
- **▼** follows a running scan; the axis is bright (`━`) where this session has scanned, dim (`─`) where not.
- **`[`** / **`]`** zoom on one range (full width), and back to all.

### 4 Board

<p align="center"><img src="docs/board.png" alt="The Board tab: port, firmware and crystal, and the board tools" width="720"></p>

- **Selftest**: checks the radio and the cell search with built-in test signals, under a minute, works anywhere.
  "PASS" (0 wrong, 0 phantoms) means the board is fine; an empty scan then just means no cell is in reach.
- **Read crystal**: the board's stored crystal correction (ppb). The first scan that finds a cell measures and
  stores it; until then scans are about twice as slow.
- **Clear crystal…**: forget it (asks first); the next scan measures it again.
- **Memory**: free memory on the board.

### 5 Console

Every line the board prints (errors in red), and a command line for any console command: `scan 3`,
`scan 2140 2150` (a range in MHz), `lock 2140.0 37`, `xtal`, `diag 2140.0`, `gain <n>`, `ppb <n>`, `heap`. The other
tabs follow what you type here too (a scan started here shows in the Scan and Spectrum tabs).

## Keys

| Key | Where | What |
|---|---|---|
| `1` … `5` | anywhere | Switch tab |
| `s` | anywhere | Start the scan picked in the Scan tab |
| `Enter`, `l` | Scan table | Lock the signal meter on the selected cell |
| `x` | anywhere | Stop the signal meter |
| `h` | anywhere | Hide / show cell ID and area code |
| `e` | anywhere | Export the scan |
| `[`, `]` | anywhere | Spectrum: zoom on the previous / next range |
| `Esc` | in a text box | Leave it, so the keys above work again |
| `Tab`, `Shift+Tab` | anywhere | Move between controls |
| `Ctrl+P` | anywhere | Command palette (also: theme) |
| `q` | anywhere | Quit (the board keeps running whatever it was doing) |

While a text box has the focus (MHz, PCI, console), keys type into it instead.

## Good to know

- **Connecting does not reset the board**, so it never interrupts a scan in progress: the TUI picks up wherever the
  board is. Unplug and replug: it reconnects by itself.
- **One command at a time.** The board runs one command and only then reads the next; buttons are disabled meanwhile.
  **A scan cannot be stopped** once started (the firmware has no way to); the signal meter can.
- **One program at a time** on the port: close `idf.py monitor` and `screen` first (the TUI says so when it finds the port locked).
- **Times are estimates.** They start from the usual pace and follow the board's own as the scan goes. Before the
  crystal is known, a scan takes about 0.33 s per 100 kHz step instead of 0.15 s: a full scan about 16 minutes
  instead of 8 (measured on a real board: 3005 steps in 979 s). Scans slow down a little where they find cells.
- **Privacy:** a scan tells where you are. Hide the IDs (`h`) before you share a screenshot; exports always contain
  them.

## Troubleshooting

| What you see | What to do |
|---|---|
| "no board found" | Plug the board into its native USB port (not the UART one, if it has two). Check `ls /dev/cu.usbmodem*` (macOS) or `ls /dev/ttyACM*` (Linux); give it with `--port`. |
| "is in use by another program" | Close `idf.py monitor`, `screen` or another TUI. (A program that opens the port without locking it is not detected: their output then mixes, so close those too.) |
| Linux: "Permission denied" | Add yourself to the serial group (`sudo usermod -aG dialout $USER`, then log in again). |
| "connecting…" and nothing more | The board does not answer: is the cell scanner flashed on it? Look at the Console tab: boot messages in a loop mean the firmware does not start (see the main README's troubleshooting). |
| "The board reset." | It restarted (power, the RESET button, or a crash): it is ready again after a few seconds; a scan that was running is lost. |
| Empty table after a scan | Run the selftest: if it passes, no cell is in reach. Go near a window, use a better antenna, try other bands. |
| "Cells found, but none clear enough to measure the crystal" | The cells are weak (SNR of a few dB, "no MIB"): the board measures the crystal only on a clearly decoded cell, so it stays unmeasured, scans stay at half speed and frequencies read a few kHz off. A better antenna or a spot nearer a window helps; then scan again. |
| Signal meter: offset of several kHz | The crystal is not measured yet (the meter says so): the offset is the board's own clock error, not the cell's. It goes away once a scan measures the crystal. |
| Garbled boxes or lines | Use a terminal with Unicode and 256 colours (macOS Terminal, iTerm2, most Linux terminals). |

## Exported scans

`e` writes `~/nomodem-scans/scan-YYYYMMDD-HHMMSS.jsonl`: one JSON object per cell, the firmware's `JSON` line
(fields: `mhz`, `band`, `pci`, `duplex`, `cp`, `signal_db`, `snr_db`, and when known `prb`, `ports`, `offset_hz`,
`xtal_ppb`, `plmn`, `tac`, `cell_id`, `barred`) plus `_seen`, the time the TUI received it. Cells still "measuring…"
are left out.

## How it works

```
 board (USB-Serial-JTAG console)
   │  bytes                            ▲  commands ("scan 1\r", "lock 2140.0\r", "\r" to stop the meter)
   ▼                                   │
 port.Port ── read thread ──► protocol.LineSplitter ──► events ──► NoModemApp.handle()
                                                                  │ state: offline / unknown / idle /
                                                                  │        scan / lock / busy / booting
                                                                  ▼
                                                     Scan table · Signal · Spectrum · Board · Console
```

| File | What |
|---|---|
| `nomodem_tui/protocol.py` | The frequency plan (bands and ranges as the firmware sees them) and one parser per console line, each mirroring a `P(...)` format in `apps/cell_scan/main/*.c` or the shell in `apps/lab_shell.c`. Pure functions. |
| `nomodem_tui/port.py` | Opens the port raw, without touching DTR/RTS: pyserial's way resets the ESP32-S3 (see `scripts/lab/board.py`). Finds the board's port. |
| `nomodem_tui/app.py` | The Textual app: the reader thread, the state machine (the shell's `lte>` prompt means idle), the five tabs. |
| `nomodem_tui/spectrum.py` | The spectrum widget (broken axis, eighth-block bars). |
| `nomodem_tui/fake_board.py` | The simulated board for `--demo` and the tests: same shell, same output formats. |
| `nomodem_tui/app.tcss` | Layout and colours. |

The state follows the board's shell: a command is sent only at the prompt; the next prompt means it finished. A
running scan or meter is recognised from its output, so the TUI also follows commands typed in its console, and
picks up a scan that was already running when it connected.

## Development

```sh
cd tui
uv run pytest                    # 18 tests, about 25 s
uv run nomodem-tui --demo --speed 20
```

- `tests/test_protocol.py`: the parser against lines the board prints (README examples and a real ESP32-S3
  session), the line splitter, the band plan, and the simulator through the same parser.
- `tests/test_app.py`: the whole app against the simulated board, driven like a person would: scan, table, hide IDs,
  export, lock, stop, the meter's 10-minute restart, keys versus text boxes, the one-command guard, reconnecting,
  the warning when the cells are too weak to measure the crystal, the time estimate without a crystal.

**If the firmware's output changes**, change the pattern in `protocol.py`, the simulator in `fake_board.py`, and add
the new line to `test_protocol.py`. Lines the parser does not know still show in the Console tab.

A Textual pitfall met here: a method named `on_<something>` on the app is an event handler to Textual (an `on_idle`
method is called whenever the UI is idle). Name other methods differently.

Licence: AGPL-3.0-or-later, like the rest of the repository.
