"""Write the three install icons as PNG files, from the standard library alone.

The picture: a full-bleed dark square, a rising line, and a faint wedge that widens to the right
of the line's last point. Everything is drawn inside the middle 80% of the square, the part a
phone keeps when it crops an icon to a circle or a rounded square (the maskable safe zone).

Each size is drawn directly, never scaled from another. Pixels are 8-bit RGBA, there is no time
stamp or text chunk, and the same code gives the same bytes on every run.

Usage: python scripts/make_icons.py --out site/static/icons
"""

import argparse
import math
import struct
import sys
import zlib
from pathlib import Path

SIZES = {"icon-192.png": 192, "icon-512.png": 512, "apple-touch-icon.png": 180}
BACKGROUND = (15, 18, 23)        # #0f1217
ACCENT = (76, 141, 255)          # #4c8dff
WEDGE_OPACITY = 0.22             # faint: the wedge is a hint of the widening range, not a shape
LINE_WIDTH = 0.05                # of the side of the square
# points as fractions of the side of the square; x from 0.16 to 0.84, y from 0.24 to 0.70
LINE = [(0.16, 0.70), (0.28, 0.60), (0.38, 0.66), (0.50, 0.50), (0.60, 0.55), (0.68, 0.40)]
WEDGE = [(0.68, 0.40), (0.84, 0.24), (0.84, 0.56)]
SIGNATURE = b"\x89PNG\r\n\x1a\n"


def segment_distance(x, y, a, b):
    """Distance from the point (x, y) to the segment a-b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    t = ((x - a[0]) * dx + (y - a[1]) * dy) / (dx * dx + dy * dy)
    t = max(0.0, min(1.0, t))
    return math.hypot(x - (a[0] + t * dx), y - (a[1] + t * dy))


def inside_distance(x, y, triangle):
    """How far the point is inside the triangle, measured to its nearest edge; negative outside."""
    a, b, c = triangle
    turn = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    orient = 1.0 if turn > 0 else -1.0
    best = math.inf
    for p, q in ((a, b), (b, c), (c, a)):
        dx, dy = q[0] - p[0], q[1] - p[1]
        side = (dx * (y - p[1]) - dy * (x - p[0])) / math.hypot(dx, dy)
        best = min(best, side * orient)
    return best


def coverage(distance_inside):
    """Share of a pixel that is covered when its centre is this far inside an edge: one pixel of soft edge."""
    return max(0.0, min(1.0, distance_inside + 0.5))


def pixel(x, y, line, wedge, half_width):
    """The RGBA bytes of the pixel whose centre is (x, y): the wedge over the background, the line over that."""
    colour = [float(c) for c in BACKGROUND]
    shares = ((coverage(inside_distance(x, y, wedge)) * WEDGE_OPACITY),
              coverage(half_width - min(segment_distance(x, y, line[i], line[i + 1])
                                        for i in range(len(line) - 1))))
    for share in shares:
        colour = [c + (a - c) * share for c, a in zip(colour, ACCENT)]
    return bytes([int(round(c)) for c in colour] + [255])


def draw(side):
    """The raw scan lines of a side x side icon: a filter byte 0, then RGBA for each pixel."""
    line = [(x * side, y * side) for x, y in LINE]
    wedge = [(x * side, y * side) for x, y in WEDGE]
    half_width = LINE_WIDTH * side / 2
    margin = half_width + 2                      # beyond this the pixel is plain background
    xs, ys = [p[0] for p in line + wedge], [p[1] for p in line + wedge]
    left, right, top, bottom = min(xs) - margin, max(xs) + margin, min(ys) - margin, max(ys) + margin
    plain = bytes(BACKGROUND) + b"\xff"
    rows = []
    for row in range(side):
        cells = [pixel(col + 0.5, row + 0.5, line, wedge, half_width)
                 if left <= col + 0.5 <= right and top <= row + 0.5 <= bottom else plain
                 for col in range(side)]
        rows.append(b"\x00" + b"".join(cells))
    return b"".join(rows)


def chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)


def png(side):
    """A PNG file of the icon: signature, IHDR (8-bit RGBA), one IDAT, IEND."""
    header = struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0)
    return (SIGNATURE + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(draw(side), 9))
            + chunk(b"IEND", b""))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="make_icons.py", description="Write the install icons.")
    parser.add_argument("--out", required=True, help="folder to write the three PNG files into")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, side in SIZES.items():
        (out / name).write_bytes(png(side))
        print(f"wrote {name} ({side}x{side})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
