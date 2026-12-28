#!/usr/bin/env python3
"""Tell what a person sees at the place of the program name in the top bar.

check.sh calls it with two screenshots: the first without a window in front, the second with one.
The answer is "a new name", "no name" or "the name of the last program". It does not read
the letters: that is left to the one who looks at the picture.
"""

import argparse
import struct
import sys
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "assets"))

from make_corners import read_png  # noqa: E402

# The place after the menu icon; the longest name of the desktop and of Claude Code fits into it.
LEFT, RIGHT, HEIGHT = 30, 130, 28
# The three channels of a dark letter together; the bar itself is almost white.
DARK = 300
# «Рабочий стол» in bold has several hundred dark pixels, a speck of dust a few.
LEAST = 60


def letters(picture: bytes) -> set[tuple[int, int]]:
    """Return the dark pixels at the place of the name."""
    found = set()
    for y, row in enumerate(read_png(picture, HEIGHT)):
        for x, colour in enumerate(row[LEFT:RIGHT]):
            if colour and sum(bytes.fromhex(colour.removeprefix("c #"))) < DARK:
                found.add((x, y))
    return found


def verdict(empty: bytes, window: bytes) -> str:
    """Compare the two pictures."""
    name, last = letters(empty), letters(window)
    if len(name) < LEAST:
        return "no name"
    return "the name of the last program" if name == last else "a new name"


def main() -> None:
    """Read the files and print the answer."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("empty", type=Path)
    parser.add_argument("window", type=Path)
    args = parser.parse_args()
    try:
        answer = verdict(args.empty.read_bytes(), args.window.read_bytes())
    except (OSError, ValueError, KeyError, struct.error, zlib.error) as error:
        raise SystemExit(f"check-bar: {error}") from error
    sys.stdout.write(f"{answer}\n")


if __name__ == "__main__":
    main()
