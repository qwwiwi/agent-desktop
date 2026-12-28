#!/usr/bin/env python3
"""Draw round lower corners for an xfwm4 theme, with the curve of its own upper ones.

A frame of xfwm4 lies around the window, and the lower border is one pixel high: the theme alone cannot
take the corner of the window itself away. So the work is shared. The pictures made here carry the
line of the border around the curve, and desk_corners.py cuts the window along the same curve,
which it reads from these pictures. Letters: a is outside, b is the line, c is the window.
"""

import argparse
import logging
import math
import re
import struct
import zlib
from pathlib import Path

LOG = logging.getLogger("desk-corners")

# The usual curve, for a theme whose upper corner cannot be read.
RADIUS = 12
STATES = ("active", "inactive")
CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}

Picture = list[list[str | None]]


def unfiltered(data: bytes, line: int, step: int) -> list[bytearray]:
    """Undo the filters of PNG rows.

    Args:
        data: The unpacked stream, one filter byte before every row.
        line: Bytes in a row without the filter byte.
        step: Bytes from a pixel to the one on its left, at least 1.

    Returns:
        The rows.
    """
    rows: list[bytearray] = []
    above = bytearray(line)
    for start in range(0, len(data) - line, line + 1):
        kind, row = data[start], bytearray(data[start + 1 : start + 1 + line])
        for index in range(line):
            left = row[index - step] if index >= step else 0
            corner = above[index - step] if index >= step else 0
            up = above[index]
            if kind == 4:
                guess = left + up - corner
                near = min((left, up, corner), key=lambda item: abs(guess - item))
            else:
                near = (0, left, up, (left + up) // 2)[kind]
            row[index] = (row[index] + near) & 255
        rows.append(row)
        above = row
    return rows


def read_png(data: bytes, most: int | None = None) -> Picture:
    """Return the pixels of a PNG as XPM colours; None is a clear pixel.

    Args:
        data: The file.
        most: How many upper rows are enough; all of them if it is not given.

    Raises:
        ValueError: A kind of PNG that themes do not use.
    """
    chunks: dict[bytes, bytes] = {}
    place = 8
    while place < len(data):
        size, name = struct.unpack(">I4s", data[place : place + 8])
        chunks[name] = chunks.get(name, b"") + data[place + 8 : place + 8 + size]
        place += size + 12
    width, height, depth, kind, _, _, interlaced = struct.unpack(">IIBBBBB", chunks[b"IHDR"])
    if depth > 8 or interlaced or kind not in CHANNELS:
        raise ValueError("unknown kind of PNG")
    channels = CHANNELS[kind]
    line = (width * channels * depth + 7) // 8
    height = height if most is None else min(height, most)
    packed = zlib.decompress(chunks[b"IDAT"])[: height * (line + 1)]
    rows = unfiltered(packed, line, max(1, channels * depth // 8))
    if len(rows) != height:
        raise ValueError("broken PNG")
    palette, clear = chunks.get(b"PLTE", b""), chunks.get(b"tRNS", b"")

    def pixel(row: bytearray, x: int) -> str | None:
        if depth < 8:
            shift = 8 - depth * (x % (8 // depth) + 1)
            values = [row[x * depth // 8] >> shift & (1 << depth) - 1]
        else:
            values = list(row[x * channels : (x + 1) * channels])
        alpha = 255
        if kind == 3:
            index = values[0]
            alpha = clear[index] if index < len(clear) else 255
            values = list(palette[index * 3 : index * 3 + 3])
        elif kind in (4, 6):
            alpha = values.pop()
        if len(values) == 1:
            values = [values[0] * 255 // ((1 << depth) - 1)] * 3
        # xfwm4 knows only fully clear and fully solid pixels.
        return "c #{:02x}{:02x}{:02x}".format(*values) if alpha >= 128 else None

    return [[pixel(row, x) for x in range(width)] for row in rows]


def read_xpm(text: str) -> Picture:
    """Return the pixels of an XPM; a colour keeps the name that xfwm4 takes from the GTK theme."""
    lines = re.findall(r'"([^"]*)"', text)
    _, _, colours, letters = (int(item) for item in lines[0].split()[:4])
    palette = {
        line[:letters]: None if re.search(r"\bc\s+none\b", line[letters:], re.IGNORECASE) else line[letters:].strip()
        for line in lines[1 : 1 + colours]
    }
    return [
        [palette[line[x : x + letters]] for x in range(0, len(line), letters)] for line in lines[1 + colours :]
    ]


def read_part(theme: Path, name: str) -> Picture:
    """Return the picture of a part of the frame; xfwm4 lays the PNG over the XPM.

    Raises:
        ValueError: There is no such picture, or it cannot be read.
    """
    png, xpm = theme / f"{name}.png", theme / f"{name}.xpm"
    if png.exists():
        return read_png(png.read_bytes())
    if xpm.exists():
        return read_xpm(xpm.read_text(encoding="latin-1"))
    raise ValueError(f"no picture {name}")


def circle(radius: int) -> list[int]:
    """Return how many pixels are outside in each row, from the edge of the window inwards."""
    return [
        sum(math.hypot(radius - x - 0.5, radius - row - 0.5) > radius for x in range(radius))
        for row in range(radius)
    ]


def upper_curve(theme: Path) -> list[int]:
    """Return the curve of the upper left corner, or the usual one if there is none to read."""
    try:
        picture = read_part(theme, "top-left-active")
    except (ValueError, KeyError, IndexError, struct.error, zlib.error) as error:
        LOG.warning("upper corner: %s, a circle of %s px instead", error, RADIUS)
        return circle(RADIUS)
    curve = []
    for row in picture:
        clear = next((x for x, colour in enumerate(row) if colour), len(row))
        if not clear:
            break
        curve.append(clear)
    if not curve or curve != sorted(curve, reverse=True) or curve[0] > 40:
        LOG.warning("the upper corner is not round: %s, a circle of %s px instead", curve, RADIUS)
        return circle(RADIUS)
    return curve


def corner(curve: list[int]) -> list[str]:
    """Draw the lower left corner.

    Args:
        curve: How many pixels are outside in each row, from the edge of the window inwards.

    Returns:
        Rows of letters, the upper one first.
    """
    size = max(curve[0], len(curve)) + 1
    outside = curve + [0] * (size - len(curve))
    rows = []
    for row, clear in enumerate(outside):
        # A pixel belongs to the line if the one below it or on its left is outside.
        inside = size if row == 0 else max(clear + 1, outside[row - 1])
        rows.append("a" * clear + "b" * (inside - clear) + "c" * (size - inside))
    return rows[::-1]


def replace_corners(theme: Path) -> int:
    """Write the lower corners of the theme in place of its own.

    Args:
        theme: The xfwm4 folder.

    Returns:
        The size of the corner in pixels.

    Raises:
        ValueError: The lower border is not one pixel high: the line drawn here would leave a gap.
    """
    rows = corner(upper_curve(theme))
    size = len(rows)
    for state in STATES:
        border = read_part(theme, f"bottom-{state}")
        if len(border) != 1:
            raise ValueError(f"the lower border is {len(border)} px high")
        line = next((colour for colour in border[0] if colour), "c None")
        for side in ("left", "right"):
            for kind in ("png", "xpm", "svg"):
                (theme / f"bottom-{side}-{state}.{kind}").unlink(missing_ok=True)
            drawn = rows if side == "left" else [row[::-1] for row in rows]
            lines = [f"{size} {size} 3 1", "a c None", f"b {line}", "c c None", *drawn]
            body = ",\n".join(f'"{item}"' for item in lines)
            text = f"/* XPM */\nstatic char * desk_corner[] = {{\n{body}}};\n"
            (theme / f"bottom-{side}-{state}.xpm").write_text(text, encoding="latin-1")
    return size


def main() -> None:
    """Replace the corners; a theme without the usual lower border stops the build."""
    logging.basicConfig(level=logging.INFO, format="[corners] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("theme", type=Path)
    args = parser.parse_args()
    try:
        size = replace_corners(args.theme)
    except ValueError as error:
        raise SystemExit(f"{error}: the theme has another layout now") from error
    LOG.info("lower corners of %s px drawn", size)


if __name__ == "__main__":
    main()
