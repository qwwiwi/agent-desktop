#!/usr/bin/env python3
"""Generate the Desk wallpapers as SVG: large smooth forms in calm daylight colours.

The desktop scales the picture to cover the screen and cuts the rest.

"""

import argparse
from dataclasses import dataclass
from pathlib import Path

# The sky at dawn: where each colour stands and the colour. Blue turns warm through white,
# because a direct way between them is grey.
SKY = ((0, "#c9e3f8"), (0.2, "#eaf4fc"), (0.32, "#fffaf4"), (0.6, "#ffdfc0"))
HALF, TALL, ROUND = 400, 1000, 350
LEAN = -14


@dataclass(frozen=True)
class Form:
    """One large form: its place in parts of the picture, its size and colours."""

    x: float
    y: float
    size: float
    light: str
    deep: str
    shade: str


# From the far one to the near one.
WIDE = (
    Form(0.24, 0.30, 1.90, "#e6f4fd", "#a6d4f4", "#8fc4ea"),
    Form(0.98, 0.44, 1.75, "#d2eef5", "#7fc9e6", "#86c3de"),
    Form(0.74, 0.62, 2.10, "#9fd3f6", "#4b9ce2", "#2b78bd"),
)
NARROW = (
    Form(0.42, 0.30, 1.15, "#e6f4fd", "#a6d4f4", "#8fc4ea"),
    Form(0.72, 0.50, 1.10, "#d2eef5", "#7fc9e6", "#86c3de"),
    Form(0.46, 0.74, 1.30, "#9fd3f6", "#4b9ce2", "#2b78bd"),
)


def paint(form: Form, index: int) -> str:
    """Return the gradient of a form: light on the upper left edge."""
    return (
        f'<linearGradient id="form{index}" x1="0.15" y1="0" x2="0.6" y2="0.75">'
        f'<stop offset="0" stop-color="{form.light}"/><stop offset="1" stop-color="{form.deep}"/></linearGradient>'
    )


def outline(form: Form, width: int, height: int) -> tuple[str, str]:
    """Return the attributes of the place and of the shape of a form."""
    scale = form.size * height / 1024
    return (
        f'transform="translate({form.x * width:.1f} {form.y * height:.1f}) scale({scale:.4f}) rotate({LEAN})"',
        f'x="{-HALF}" y="0" width="{2 * HALF}" height="{TALL}" rx="{ROUND}"',
    )


def body(form: Form, index: int, width: int, height: int) -> str:
    """Return a form with a soft shade behind its edge."""
    place, shape = outline(form, width, height)
    return (
        f'<g id="hill{index}" {place}>'
        f'<rect {shape} fill="{form.shade}" opacity="0.24" filter="url(#soft)"/>'
        f'<rect {shape} fill="url(#form{index})"/></g>\n'
    )


def render(width: int, height: int, phone: bool = False) -> str:
    """Build the SVG text.

    Args:
        width: Picture width in pixels.
        height: Picture height in pixels.
        phone: Draw the picture for narrow screens.

    Returns:
        The SVG document.
    """
    forms = NARROW if phone else WIDE
    layers = [body(form, index, width, height) for index, form in enumerate(forms)]
    sky = "".join(f'<stop offset="{place:g}" stop-color="{colour}"/>' for place, colour in SKY)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}">\n'
        f'<defs><linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">{sky}</linearGradient>'
        '<filter id="soft" x="-0.3" y="-0.3" width="1.6" height="1.6"><feGaussianBlur stdDeviation="22"/></filter>'
        '<filter id="near" x="-0.3" y="-0.3" width="1.6" height="1.6"><feGaussianBlur stdDeviation="45"/></filter>'
        f"{''.join(paint(form, index) for index, form in enumerate(forms))}</defs>\n"
        f'<rect width="{width}" height="{height}" fill="url(#sky)"/>\n'
        f"{''.join(layers)}</svg>\n"
    )


def main() -> None:
    """Parse the arguments and write the file."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--width", type=int, default=2560)
    parser.add_argument("--height", type=int, default=1600)
    parser.add_argument("--phone", action="store_true", help="the picture for narrow screens")
    args = parser.parse_args()
    args.output.write_text(render(args.width, args.height, args.phone), encoding="utf-8")


if __name__ == "__main__":
    main()
