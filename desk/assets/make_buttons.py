#!/usr/bin/env python3
"""Draw the red, yellow and green window buttons of an xfwm4 theme with the sign always visible.

Each picture keeps the size it had, because the theme lays out the title bar by it; the theme
of a narrow screen asks for a larger one with --size. xfwm4 takes a click anywhere on the
picture, so its size is the target for a finger and the circle is only the visible part. The
theme shows the sign only under the pointer, but a finger has no pointer, and a beginner does not
know what a green circle does. The colours are those of the theme.
"""

import argparse
import logging
import re
import struct
from dataclasses import dataclass
from pathlib import Path

LOG = logging.getLogger("desk-buttons")

PAPER = "#ffffff"
# Drawn for a circle of RADIUS.
RADIUS = 7
SIGNS: dict[str, str] = {
    "close": "M-2.3 -2.3L2.3 2.3M2.3 -2.3L-2.3 2.3",
    "hide": "M-2.8 0H2.8",
    # One window, and two when the click makes it small again: a plus could mean anything.
    "maximize": "M-2.5 -2.5H2.5V2.5H-2.5Z",
    "maximize-toggled": "M-3 -1H1V3H-3ZM-1 -3H3V1",
}


@dataclass(frozen=True)
class Look:
    """Colours of a button: the circle, its edge and the sign."""

    fill: str
    edge: str
    sign: str


RED = {
    "active": Look("#f45057", "#e23b45", "#6d0a12"),
    "prelight": Look("#ff6a70", "#e23b45", "#4a0008"),
    "pressed": Look("#d32836", "#b81c2a", "#4a0008"),
}
YELLOW = {
    "active": Look("#fbc638", "#e8ad22", "#6b4300"),
    "prelight": Look("#ffd75f", "#e8ad22", "#462b00"),
    "pressed": Look("#dc9f14", "#c0890b", "#462b00"),
}
GREEN = {
    "active": Look("#3bdc4c", "#25bf37", "#07500f"),
    "prelight": Look("#63ec70", "#25bf37", "#033608"),
    "pressed": Look("#17b826", "#109c1e", "#033608"),
}
COLOURS: dict[str, dict[str, Look]] = {
    "close": RED,
    "hide": YELLOW,
    "maximize": GREEN,
    "maximize-toggled": GREEN,
}
# A window behind another one: grey, the sign still readable.
INACTIVE = Look("#d3d5d8", "#c3c6ca", "#878b91")
STATES = ("active", "prelight", "pressed", "inactive")


def size_of(picture: Path) -> tuple[int, int]:
    """Read the size of a PNG or XPM picture.

    Args:
        picture: The file.

    Returns:
        Width and height in pixels.

    Raises:
        ValueError: The file is neither.
    """
    data = picture.read_bytes()
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    found = re.search(rb'"\s*(\d+)\s+(\d+)\s+\d+\s+\d+', data)
    if found is None:
        raise ValueError(f"{picture}: not a PNG or XPM picture")
    return int(found[1]), int(found[2])


def draw(name: str, state: str, width: int, height: int, radius: float = RADIUS) -> str:
    """Return one button as SVG text."""
    look = COLOURS[name].get(state, INACTIVE)
    scale = min(radius, width / 2, height / 2) / RADIUS
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">'
        f'<g transform="translate({width / 2:g} {height / 2:g}) scale({scale:g})">'
        # xfwm4 knows only fully clear and fully solid pixels: a soft edge needs paper under it.
        f'<circle r="{RADIUS + 1}" fill="{PAPER}"/><circle r="{RADIUS}" fill="{look.edge}"/>'
        f'<circle r="{RADIUS - 0.5}" fill="{look.fill}"/>'
        f'<path d="{SIGNS[name]}" fill="none" stroke="{look.sign}" stroke-width="1.4" '
        'stroke-linecap="round" stroke-linejoin="round"/></g></svg>\n'
    )


def replace_buttons(theme: Path, size: tuple[int, int] | None = None, radius: float = RADIUS) -> int:
    """Write an SVG for every button picture of the theme and remove the picture.

    Args:
        theme: The xfwm4 folder.
        size: Width and height of every button; without it each keeps its own.
        radius: Radius of the visible circle.

    Returns:
        How many buttons were drawn.
    """
    count = 0
    for name in SIGNS:
        for state in STATES:
            old = [theme / f"{name}-{state}.{kind}" for kind in ("png", "xpm")]
            old = [picture for picture in old if picture.exists()]
            if not old:
                continue
            width, height = size or size_of(old[0])
            text = draw(name, state, width, height, radius)
            for picture in old:
                picture.unlink()
            (theme / f"{name}-{state}.svg").write_text(text, encoding="utf-8")
            count += 1
    return count


def main() -> None:
    """Replace the buttons; an unknown theme layout stops the build."""
    logging.basicConfig(level=logging.INFO, format="[buttons] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("theme", type=Path)
    parser.add_argument("--size", type=int, nargs=2, metavar=("WIDTH", "HEIGHT"))
    parser.add_argument("--radius", type=float, default=RADIUS)
    args = parser.parse_args()
    size = (args.size[0], args.size[1]) if args.size else None
    count = replace_buttons(args.theme, size, args.radius)
    if count < len(SIGNS):
        raise SystemExit(f"only {count} buttons found: the theme has another layout now")
    LOG.info("%s buttons drawn", count)


if __name__ == "__main__":
    main()
