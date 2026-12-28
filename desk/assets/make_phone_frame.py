#!/usr/bin/env python3
"""Make the title bar of an xfwm4 theme high enough for a finger.

xfwm4 has no setting for the height of the title bar: it is the height of the pictures. The
pictures of the title and of the upper corners are stretched here, so the bar keeps the colours
and the shape of the theme, whatever they are. The buttons are drawn by make_buttons.py.
"""

import argparse
import base64
import logging
import re
from pathlib import Path

from make_buttons import size_of

LOG = logging.getLogger("desk-phone-frame")

PARTS = re.compile(r"(title-[1-5]|top-left|top-right)-(active|inactive)\.(png|xpm)")
# The buttons are wide already, so they stand side by side.
THEMERC: dict[str, str] = {"button_offset": "2", "button_spacing": "0"}


def stretched_png(data: bytes, width: int, height: int) -> str:
    """Return an SVG that shows the PNG in another size; themes.sh turns it into a PNG."""
    encoded = base64.b64encode(data).decode("ascii")
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
        f'width="{width}" height="{height}"><image width="{width}" height="{height}" '
        f'preserveAspectRatio="none" xlink:href="data:image/png;base64,{encoded}"/></svg>\n'
    )


def stretched_xpm(text: str, width: int, height: int) -> str:
    """Return the XPM in another size, with the colours that xfwm4 takes from the GTK theme.

    Args:
        text: The picture.
        width: New width.
        height: New height.

    Returns:
        The new picture.

    Raises:
        ValueError: The rows do not match the header.
    """
    lines = re.findall(r'"([^"]*)"', text)
    old_width, old_height, colours, letters = (int(item) for item in lines[0].split()[:4])
    palette, rows = lines[1 : 1 + colours], lines[1 + colours :]
    if len(rows) != old_height or any(len(row) != old_width * letters for row in rows):
        raise ValueError("not an XPM picture")
    columns = [x * old_width // width * letters for x in range(width)]
    drawn = ["".join(rows[y * old_height // height][x : x + letters] for x in columns) for y in range(height)]
    body = ",\n".join(f'"{line}"' for line in [f"{width} {height} {colours} {letters}", *palette, *drawn])
    return f"/* XPM */\nstatic char * picture[] = {{\n{body}}};\n"


def stretch(theme: Path, height: int) -> int:
    """Stretch the title bar of the theme in place.

    Args:
        theme: The xfwm4 folder.
        height: New height of the title bar.

    Returns:
        How many pictures were changed.
    """
    # Read everything first: one picture may be a link to another.
    pictures = {path: (path.read_bytes(), size_of(path)) for path in theme.iterdir() if PARTS.fullmatch(path.name)}
    for path, (data, (old_width, old_height)) in pictures.items():
        # A corner keeps its shape, a title part is as wide as before.
        width = old_width if path.name.startswith("title") else max(1, round(old_width * height / old_height))
        path.unlink()
        if path.suffix == ".png":
            path.with_suffix(".svg").write_text(stretched_png(data, width, height), encoding="utf-8")
        else:
            path.write_text(stretched_xpm(data.decode("latin-1"), width, height), encoding="latin-1")
    return len(pictures)


def set_values(themerc: Path) -> None:
    """Write THEMERC over the values of the theme."""
    lines = themerc.read_text(encoding="utf-8").splitlines()
    kept = [line for line in lines if line.split("=")[0].strip() not in THEMERC]
    ours = [f"{name}={value}" for name, value in THEMERC.items()]
    themerc.write_text("\n".join([*kept, *ours]) + "\n", encoding="utf-8")


def main() -> None:
    """Change the theme; an unknown layout stops the build."""
    logging.basicConfig(level=logging.INFO, format="[phone-frame] %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("theme", type=Path)
    parser.add_argument("--height", type=int, required=True)
    args = parser.parse_args()
    if not any(args.theme.glob("title-3-active.*")):
        raise SystemExit("no title bar found: the theme has another layout now")
    count = stretch(args.theme, args.height)
    set_values(args.theme / "themerc")
    LOG.info("%s pictures stretched to %s px", count, args.height)


if __name__ == "__main__":
    main()
