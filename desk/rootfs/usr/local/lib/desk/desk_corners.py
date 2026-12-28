#!/usr/bin/env python3
"""Round the lower corners of windows, as macOS does.

xfwm4 rounds only the frame, and at the lower corners the window itself reaches the edge. Its frame
takes over the shape a window has (X Shape), so this program gives every framed window a shape whose
lower corners are cut along the curve of the theme, see make_corners.py. The compositor stays as it
is and nothing is drawn again while a window stands still. Without this program the corners are
square and nothing else changes.

A maximised or a full-screen window is square. A window with a shape of its own is left alone, and so
is every window under a frame that is not ours. With --check it changes nothing and prints
the windows that ought to be round and are not.
"""

import argparse
import ctypes
import logging
import re
import subprocess
import sys
from collections.abc import Callable
from ctypes import POINTER, byref, c_char_p, c_int, c_long, c_uint, c_ulong, c_void_p
from dataclasses import dataclass, field
from pathlib import Path

LOG = logging.getLogger("desk-corners")

THEMES = Path("/usr/share/themes")
PROPERTY_NOTIFY, CONFIGURE_NOTIFY = 28, 22
STRUCTURE_MASK, PROPERTY_MASK = 1 << 17, 1 << 22
SHAPE_BOUNDING, SHAPE_SET, YX_BANDED = 0, 0, 3
SQUARE_STATES = {"_NET_WM_STATE_MAXIMIZED_VERT", "_NET_WM_STATE_MAXIMIZED_HORZ", "_NET_WM_STATE_FULLSCREEN"}
# A window manager that takes the frame away from a window with a shape would make an endless loop.
MOST_LOSSES = 3

Rectangle = tuple[int, int, int, int]


@dataclass(frozen=True)
class Look:
    """What decides about the corners of a window.

    Attributes:
        width: Width without the frame.
        height: Height without the frame.
        frame: Width of the frame on the left, on the right, at the top and at the bottom.
        states: Names from _NET_WM_STATE.
        shaped: The window has a shape, ours or its own.
    """

    width: int
    height: int
    frame: tuple[int, int, int, int]
    states: frozenset[str]
    shaped: bool


def read_curve(picture: str) -> list[int]:
    """Return where the window begins in each row of the lower left corner, the upper row first.

    Args:
        picture: The XPM that make_corners.py has written.

    Returns:
        Pixels from the left edge of the frame; empty for a picture of another theme.
    """
    if "desk_corner" not in picture:
        return []
    rows = [row for row in re.findall(r'"([^"]*)"', picture) if re.fullmatch("a*b+c*", row)]
    return [len(row.rstrip("c")) for row in rows]


def outline(look: Look, curve: list[int]) -> list[Rectangle]:
    """Return the shape of the window: x, y, width and height of each part, from the top down.

    Args:
        look: The window.
        curve: What read_curve() has returned.

    Returns:
        The parts; empty if the window stays square.
    """
    left, right, top, bottom = look.frame
    if not curve or not top or look.states & SQUARE_STATES:
        return []
    if min(look.width, look.height) < 4 * len(curve):
        return []
    rows = curve[: len(curve) - bottom] if bottom else curve
    first = look.height - len(rows)
    parts = [(0, 0, look.width, first)]
    for y, start in enumerate(rows, first):
        before, after = max(0, start - left), max(0, start - right)
        parts.append((before, y, look.width - before - after, 1))
    return parts


class AnyEvent(ctypes.Structure):
    """The common beginning of XPropertyEvent and XConfigureEvent."""

    _fields_ = [
        ("type", c_int),
        ("serial", c_ulong),
        ("send_event", c_int),
        ("display", c_void_p),
        ("window", c_ulong),
        ("atom", c_ulong),
    ]


class Event(ctypes.Union):
    """XEvent: Xlib writes up to 24 longs."""

    _fields_ = [("any", AnyEvent), ("pad", c_long * 24)]


class XRectangle(ctypes.Structure):
    """XRectangle of Xlib."""

    _fields_ = [
        ("x", ctypes.c_short),
        ("y", ctypes.c_short),
        ("width", ctypes.c_ushort),
        ("height", ctypes.c_ushort),
    ]


ErrorHandler = ctypes.CFUNCTYPE(c_int, c_void_p, c_void_p)


@ErrorHandler
def ignore_error(_display: int, _event: int) -> int:
    """Go on: a window may be closed between a question and its answer."""
    return 0


class Screen:
    """The few calls of Xlib that are needed here."""

    def __init__(self) -> None:
        """Connect to the X server.

        Raises:
            OSError: There is no X server or no library.
        """
        self.x11 = ctypes.CDLL("libX11.so.6")
        self.xext = ctypes.CDLL("libXext.so.6")
        self.declare()
        self.x11.XSetErrorHandler(ignore_error)
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise OSError("no X server")
        if not self.xext.XShapeQueryExtension(self.display, byref(c_int()), byref(c_int())):
            raise OSError("the X server has no shapes")
        self.root = self.x11.XDefaultRootWindow(self.display)

    def declare(self) -> None:
        """Tell ctypes the types: a pointer cut to 32 bits would crash the program."""
        display, window = c_void_p, c_ulong
        numbers = [POINTER(c_int)] * 2 + [POINTER(c_uint)] * 2
        x11, xext = self.x11, self.xext
        x11.XOpenDisplay.argtypes, x11.XOpenDisplay.restype = [c_char_p], display
        x11.XDefaultRootWindow.argtypes, x11.XDefaultRootWindow.restype = [display], window
        x11.XSetErrorHandler.argtypes, x11.XSetErrorHandler.restype = [ErrorHandler], c_void_p
        x11.XInternAtom.argtypes, x11.XInternAtom.restype = [display, c_char_p, c_int], c_ulong
        x11.XGetAtomName.argtypes, x11.XGetAtomName.restype = [display, c_ulong], c_void_p
        x11.XSelectInput.argtypes = [display, window, c_long]
        x11.XNextEvent.argtypes = [display, POINTER(Event)]
        x11.XPending.argtypes = [display]
        x11.XFree.argtypes = [c_void_p]
        x11.XGetGeometry.argtypes = [display, window, POINTER(c_ulong), *numbers, *[POINTER(c_uint)] * 2]
        x11.XGetWindowProperty.argtypes = [
            *(display, window, c_ulong, c_long, c_long, c_int, c_ulong),
            *(POINTER(c_ulong), POINTER(c_int), POINTER(c_ulong), POINTER(c_ulong), POINTER(c_void_p)),
        ]
        xext.XShapeQueryExtension.argtypes = [display, POINTER(c_int), POINTER(c_int)]
        extents = [POINTER(c_int)] * 3 + [POINTER(c_uint)] * 2
        xext.XShapeQueryExtents.argtypes = [display, window, *extents, *extents]
        xext.XShapeCombineRectangles.argtypes = [
            *(display, window, c_int, c_int, c_int, POINTER(XRectangle), c_int, c_int, c_int),
        ]
        xext.XShapeCombineMask.argtypes = [display, window, c_int, c_int, c_int, c_ulong, c_int]

    def atom(self, name: str) -> int:
        """Return the number of a name."""
        return int(self.x11.XInternAtom(self.display, name.encode("ascii"), 0))

    def name(self, atom: int) -> str:
        """Return the name of a number."""
        text = self.x11.XGetAtomName(self.display, atom)
        if not text:
            return ""
        value = ctypes.string_at(text).decode("latin-1")
        self.x11.XFree(text)
        return value

    def values(self, window: int, name: str) -> list[int]:
        """Return a property that holds numbers; empty if there is none."""
        kind, form, count, rest, data = c_ulong(), c_int(), c_ulong(), c_ulong(), c_void_p()
        failed = self.x11.XGetWindowProperty(
            *(self.display, window, self.atom(name), 0, 4096, 0, 0),
            *(byref(kind), byref(form), byref(count), byref(rest), byref(data)),
        )
        if failed or not data:
            return []
        # Xlib gives numbers of 32 bits as longs.
        found = list(ctypes.cast(data, POINTER(c_ulong))[: count.value]) if form.value == 32 else []
        self.x11.XFree(data)
        return found

    def windows(self) -> list[int]:
        """Return the windows the window manager takes care of."""
        return self.values(self.root, "_NET_CLIENT_LIST")

    def look(self, window: int) -> Look | None:
        """Return what decides about the corners, or None if the window is gone."""
        parent, x, y, width, height = c_ulong(), c_int(), c_int(), c_uint(), c_uint()
        place = byref(parent), byref(x), byref(y), byref(width), byref(height), byref(c_uint()), byref(c_uint())
        if not self.x11.XGetGeometry(self.display, window, *place):
            return None
        shaped = c_int()
        spare = [byref(c_int()), byref(c_int()), byref(c_uint()), byref(c_uint())]
        self.xext.XShapeQueryExtents(self.display, window, byref(shaped), *spare, byref(c_int()), *spare)
        frame = self.values(window, "_NET_FRAME_EXTENTS")
        left, right, top, bottom = frame if len(frame) == 4 else (0, 0, 0, 0)
        states = frozenset(self.name(atom) for atom in self.values(window, "_NET_WM_STATE"))
        return Look(width.value, height.value, (left, right, top, bottom), states, bool(shaped.value))

    def cut(self, window: int, parts: list[Rectangle]) -> None:
        """Give the window this shape; no parts take the shape away."""
        if parts:
            shape = (XRectangle * len(parts))(*(XRectangle(*part) for part in parts))
            self.xext.XShapeCombineRectangles(
                self.display, window, SHAPE_BOUNDING, 0, 0, shape, len(parts), SHAPE_SET, YX_BANDED
            )
        else:
            self.xext.XShapeCombineMask(self.display, window, SHAPE_BOUNDING, 0, 0, 0, SHAPE_SET)

    def listen(self, window: int) -> None:
        """Ask for the changes of a window."""
        mask = PROPERTY_MASK if window == self.root else PROPERTY_MASK | STRUCTURE_MASK
        self.x11.XSelectInput(self.display, window, mask)

    def wait(self) -> set[tuple[int, str]]:
        """Wait for changes and return all that have come: the window and the property or "size"."""
        changes: set[tuple[int, str]] = set()
        event = Event()
        while True:
            self.x11.XNextEvent(self.display, byref(event))
            if event.any.type == CONFIGURE_NOTIFY:
                changes.add((event.any.window, "size"))
            elif event.any.type == PROPERTY_NOTIFY:
                changes.add((event.any.window, self.name(event.any.atom)))
            if changes and not self.x11.XPending(self.display):
                return changes


def theme_curve() -> list[int]:
    """Return the curve of the present window frame; empty if the client has chosen another one."""
    command = ["xfconf-query", "-c", "xfwm4", "-p", "/general/theme"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
        picture = THEMES / Path(done.stdout.strip()).name / "xfwm4/bottom-left-active.xpm"
        return read_curve(picture.read_text(encoding="latin-1"))
    except (OSError, subprocess.TimeoutExpired):
        return []


@dataclass
class Corners:
    """Keeps the lower corners of all windows round.

    Attributes:
        screen: The X server.
        read_theme: Returns the curve of the window frame.
        curve: The curve in use.
        cuts: The shape each window has from here; an empty one is square.
        foreign: Windows that are left alone.
        losses: How often a window has lost its frame after it was cut.
    """

    screen: Screen
    read_theme: Callable[[], list[int]] = theme_curve
    curve: list[int] = field(default_factory=list)
    cuts: dict[int, list[Rectangle]] = field(default_factory=dict)
    foreign: set[int] = field(default_factory=set)
    losses: dict[int, int] = field(default_factory=dict)

    def refresh(self) -> None:
        """Take in new windows, forget closed ones and cut all of them again if necessary."""
        self.curve = self.read_theme()
        current = self.screen.windows()
        for known in (self.cuts, self.losses):
            for window in known.keys() - set(current):
                del known[window]
        self.foreign &= set(current)
        for window in current:
            if window not in self.cuts and window not in self.foreign:
                self.screen.listen(window)
            self.fit(window)

    def fit(self, window: int) -> None:
        """Cut one window, or make it square again."""
        look = None if window in self.foreign else self.screen.look(window)
        if look is None:
            return
        if window not in self.cuts:
            if look.shaped:
                self.foreign.add(window)
                return
            self.cuts[window] = []
        parts = outline(look, self.curve)
        before = self.cuts[window]
        if parts == before:
            return
        if before and not look.frame[2] and not look.states & SQUARE_STATES:
            self.losses[window] = self.losses.get(window, 0) + 1
            if self.losses[window] >= MOST_LOSSES:
                LOG.warning("window %#x loses its frame with round corners, it stays square", window)
                self.foreign.add(window)
        self.screen.cut(window, parts)
        self.cuts[window] = parts

    def handle(self, changes: set[tuple[int, str]]) -> None:
        """React to what wait() has returned."""
        if any(name in ("_NET_CLIENT_LIST", "_NET_FRAME_EXTENTS") for _, name in changes):
            # Another frame may come with another theme.
            self.refresh()
            return
        for window in {window for window, name in changes if name in ("size", "_NET_WM_STATE")}:
            if window in self.cuts:
                self.fit(window)

    def run(self) -> None:
        """Work until the X server goes away; Xlib ends the program then."""
        self.screen.listen(self.screen.root)
        self.refresh()
        while True:
            self.handle(self.screen.wait())

    def square(self) -> list[str]:
        """Return the windows that ought to be round and are not, "all round", or why nothing can be."""
        curve = self.read_theme()
        if not curve:
            return ["no round corners in this theme"]
        looks = {window: self.screen.look(window) for window in self.screen.windows()}
        framed = {window: look for window, look in looks.items() if look and outline(look, curve)}
        if not framed:
            return ["no window to be round"]
        return [f"{window:#x}" for window, look in framed.items() if not look.shaped] or ["all round"]


def main() -> None:
    """Start the program."""
    logging.basicConfig(level=logging.INFO, format="desk-corners: %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="print the windows that are not round")
    args = parser.parse_args()
    try:
        corners = Corners(Screen())
    except OSError as error:
        raise SystemExit(f"desk-corners: {error}, the corners stay square") from error
    if args.check:
        sys.stdout.write("".join(f"{line}\n" for line in corners.square()))
        return
    corners.run()


if __name__ == "__main__":
    main()
