"""Entry point for Keyr human autotyper.

Launches the Skydive-inspired floating desktop overlay by default.
Pass ``--cli`` to use the terminal menu interface instead.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="keyr",
        description="Keyr — Human-like autotyper.",
    )
    parser.add_argument(
        "-f",
        "--file",
        type=Path,
        default=None,
        help="Optional .txt/.md file to preload.",
    )
    parser.add_argument(
        "--wpm",
        type=float,
        default=None,
        help="Optional initial target typing speed in words per minute.",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Open the terminal menu interface instead of the floating overlay.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if sys.platform != "win32":
        print("Keyr requires Windows.", file=sys.stderr)
        return 1

    args = parse_args(argv)
    initial_text: str | None = None
    if args.file is not None:
        p = args.file.expanduser()
        if not p.is_file():
            print(f"Error: file not found: {p}", file=sys.stderr)
            return 1
        initial_text = p.read_text(encoding="utf-8")

    if args.cli:
        from keyr.app import KeyrMultitool

        KeyrMultitool(initial_text=initial_text, initial_wpm=args.wpm or 62.0).run()
    else:
        from keyr.overlay import KeyrOverlay

        KeyrOverlay(initial_text=initial_text, initial_wpm=args.wpm).run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
