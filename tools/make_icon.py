"""Draws keyr/ui/keyr.ico from the logo in ui/index.html, without needing an image library.

Usage: python tools/make_icon.py
"""

from __future__ import annotations

import math
from pathlib import Path
import struct
import zlib

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
OUTPUT = Path(__file__).resolve().parent.parent / "keyr" / "ui" / "keyr.ico"

# Coordinates are fractions of the icon's width
MARGIN = 0.04
RADIUS = 0.24
TILE_TOP, TILE_BOTTOM = (255, 255, 255), (220, 220, 225)
INK = (17, 17, 19)
OUTLINE = (150, 150, 158)  # keeps the edge visible on light backgrounds
OUTLINE_WIDTH = 0.012
STROKE = 0.095
LINES = (  # y, left end, right end
    (0.335, 0.27, 0.51),
    (0.500, 0.27, 0.73),
    (0.665, 0.27, 0.42),
)


def _coverage(distance: float) -> float:
    """Antialiased coverage of a pixel whose centre is ``distance`` pixels outside a shape."""
    return min(1.0, max(0.0, 0.5 - distance))


def _pixel(x: float, y: float, size: int) -> tuple[int, int, int, int]:
    half = 0.5 - MARGIN - RADIUS
    dx, dy = abs(x - 0.5) - half, abs(y - 0.5) - half
    tile = math.hypot(max(dx, 0), max(dy, 0)) + min(max(dx, dy), 0) - RADIUS

    # Small sizes need a stroke of at least 1.5 pixels to stay legible
    radius = max(STROKE, 1.5 / size) / 2
    ink = min(
        math.hypot(x - min(max(x, left), right), y - line_y) - radius
        for line_y, left, right in LINES
    )
    mix = _coverage(ink * size)
    edge = _coverage((-tile - max(OUTLINE_WIDTH, 1 / size)) * size)
    red, green, blue = (
        round(((top + (bottom - top) * y) * (1 - edge) + line * edge) * (1 - mix) + dark * mix)
        for top, bottom, line, dark in zip(TILE_TOP, TILE_BOTTOM, OUTLINE, INK)
    )
    return red, green, blue, round(255 * _coverage(tile * size))


def _render(size: int) -> list[list[tuple[int, int, int, int]]]:
    return [
        [_pixel((x + 0.5) / size, (y + 0.5) / size, size) for x in range(size)]
        for y in range(size)
    ]


def _png(rows: list) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    raw = b"".join(b"\0" + b"".join(bytes(pixel) for pixel in row) for row in rows)
    header = struct.pack(">IIBBBBB", len(rows), len(rows), 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


def _bitmap(rows: list) -> bytes:
    """32-bit icon bitmap: bottom-up BGRA rows, then an unused 1-bit mask."""
    size = len(rows)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0)
    pixels = b"".join(bytes((b, g, r, a)) for row in reversed(rows) for r, g, b, a in row)
    return header + pixels + bytes((size + 31) // 32 * 4 * size)


def main() -> None:
    images = [_png(rows) if len(rows) == 256 else _bitmap(rows) for rows in map(_render, SIZES)]
    offset = 6 + 16 * len(SIZES)
    directory = struct.pack("<HHH", 0, 1, len(SIZES))
    for size, image in zip(SIZES, images):
        directory += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    OUTPUT.write_bytes(directory + b"".join(images))
    print(f"Wrote {OUTPUT} ({offset} bytes)")


if __name__ == "__main__":
    main()
