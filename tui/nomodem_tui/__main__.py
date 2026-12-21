# SPDX-License-Identifier: AGPL-3.0-or-later
"""nomodem-tui [--port PATH] [--demo [--speed N]]"""
from __future__ import annotations

import argparse


def main() -> None:
    """Parse the command line and run the app on the board (or on the simulated one with --demo)."""
    ap = argparse.ArgumentParser(prog="nomodem-tui", description="Terminal UI for the NoModem LTE cell scanner.")
    ap.add_argument("--port", help="the board's console port (default: found automatically)")
    ap.add_argument("--demo", action="store_true", help="no board: a simulated one with made-up cells")
    ap.add_argument("--speed", type=float, default=1.0, help="with --demo: run the simulation this many times faster")
    args = ap.parse_args()

    from .app import NoModemApp, make_port_factory

    if args.demo:
        from .fake_board import FakeBoard

        def factory():
            return FakeBoard(speed=args.speed)
    else:
        factory = make_port_factory(args.port)
    NoModemApp(factory).run()


if __name__ == "__main__":
    main()
