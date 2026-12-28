#!/usr/bin/env python3
"""Fit the desktop to the screen: the full layout on a computer, one window on a phone.

The Selkies stream resizes the X screen to the client's window. This watcher waits for
that event and switches between four layouts. The client's own desktop values are saved
before the first switch to a phone and come back with the wide screen. What the client
changes on a phone is remembered for that phone layout.

On a screen narrower than NARROW_WIDTH every program window is maximised, because there is
no room to see what lies under it. The decision is made again after every change of the
screen: a phone keyboard leaves a strip of about 110 pixels, xfwm4 refuses to maximise into
it, and a window judged only once stayed in that strip after the keyboard was gone. The size
and the place a window had before its first change here come back with the wide screen.

Plank reads the work area only when it starts or when the screen changes, and at that
moment its own strip is still subtracted, so it would climb up after every resize.
That is why the dock is restarted after each change.
"""

import json
import logging
import logging.handlers
import os
import re
import select
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path

LOG = logging.getLogger("desk-layout")

SETTLE_SECONDS = 0.4
# How often the places of the windows are noted on a wide screen: dragging one makes no event here.
LOOK_SECONDS = 5.0
MAX_WAIT_SECONDS = 2.0
PHONE_WIDTH = 600
# Below this width windows are maximised, also when the bar and the dock stay as on a computer.
NARROW_WIDTH = 900
# A terminal may stop up to one line short of the free area; more means another screen's size.
FIT_GAP = 24
# The size of the Settings window on a computer: three columns, no empty half below them.
# /usr/local/bin/desk-settings opens it with the same numbers until the client has a size of his own.
SETTINGS_CLASS = "xfce4-settings-manager"
SETTINGS_SIZE = (640, 480)
# Lower than this a window is a strip left by the keyboard of a phone.
STRIP_HEIGHT = 240
# wmctrl counts the window frame twice, so a window at the very edge reports x = 2.
EDGE_GAP = 4
PHONE_HEIGHT = 500
BASE_DPI = 96
# The programs that may hold the names of Thunar's settings: the base image puts a script in the
# place of the real one.
THUNAR_FILES = (Path("/usr/bin/thunar-real"), Path("/usr/bin/thunar"))
PLANK_SCHEMA = "net.launchpad.plank.dock.settings:/net/launchpad/plank/docks/dock1/"

Runner = Callable[[list[str]], str | None]


class Unreadable(Exception):
    """The settings service gives no answer about a value: that is not the same as «not set»."""


class Mode(Enum):
    """Screen layouts."""

    DESKTOP = "desktop"
    PORTRAIT = "phone-portrait"
    LANDSCAPE = "phone-landscape"
    NARROW = "narrow"


@dataclass(frozen=True)
class Screen:
    """Size of the X screen in pixels and its density."""

    width: int
    height: int
    dpi: int = BASE_DPI


@dataclass(frozen=True)
class Area:
    """Rectangle in pixels."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class Setting:
    """One value that differs between the layouts."""

    store: str
    path: str
    kind: str = ""


SETTINGS: dict[str, Setting] = {
    "bar-height": Setting("xfce4-panel", "/panels/panel-1/size", "uint"),
    "edge-gap": Setting("xfce4-panel", "/panels/panel-2/enable-struts", "bool"),
    "clock": Setting("xfce4-panel", "/plugins/plugin-12/digital-time-format", "string"),
    "short-menu": Setting("xfce4-panel", "/plugins/plugin-20/compact-mode", "bool"),
    "terminal-font": Setting("xfce4-terminal", "/font-name", "string"),
    "window-frame": Setting("xfwm4", "/general/theme", "string"),
    "title-font": Setting("xfwm4", "/general/title_font", "string"),
    "wallpaper": Setting(
        "xfce4-desktop", "/backdrop/screen0/monitorscreen/workspace0/last-image", "string"
    ),
    "dock-icon": Setting("gsettings", "icon-size"),
    "dock-zoom": Setting("gsettings", "zoom-enabled"),
    "dock-tooltips": Setting("gsettings", "tooltips-enabled"),
    "dock-theme": Setting("gsettings", "theme"),
    "dock-width": Setting("gsettings", "alignment"),
    # Thunar reads it when it opens a window; a window that is open keeps its side pane.
    "files-pane": Setting("thunar", "/last-side-pane", "string"),
    # Settings writes its last size here, on a phone too.
    "settings-width": Setting(SETTINGS_CLASS, "/last/window-width", "int"),
    "settings-height": Setting(SETTINGS_CLASS, "/last/window-height", "int"),
}


def hidden_pane(programs: tuple[Path, ...] = THUNAR_FILES) -> dict[str, str | None]:
    """Return the setting that opens Files without the side pane, which takes a third of a phone.

    Thunar knows the value only by its own name, and that differs between versions, so the name is
    read from the program itself.

    Args:
        programs: Where to look, the first that has the name wins.

    Returns:
        The setting, or nothing if this Thunar has no such value.
    """
    for program in programs:
        try:
            names = re.findall(rb"THUNAR_SIDEPANE_TYPE_HIDDEN\w*", program.read_bytes())
        except OSError:
            continue
        if names:
            # There may be one for each kind of pane; the first by the alphabet hides the usual one.
            return {"files-pane": min(names).decode("ascii")}
    return {}


# Every narrow screen: a title bar and window buttons for a finger, the picture for a tall screen,
# and the dock as a system bar. The windows fill the screen there, so a dock that floats over the
# wallpaper would leave a coloured strip below them. It is not hidden: bringing it back takes a pointer
# at the very edge of the screen, and a finger has none.
# xfwm4 and xfdesktop take these at once, the session and the programs go on.
# None means not set: Settings is maximised there and needs no size.
NARROW_VALUES: dict[str, str | None] = {
    "window-frame": "Desk-Light-Phone",
    "title-font": "Inter Semi-Bold 13",
    "wallpaper": "/usr/share/backgrounds/desk/desk-phone.png",
    "settings-width": None,
    "settings-height": None,
    "dock-theme": "'Desk-Bar'",
    "dock-width": "'fill'",
    # The bar stands on the edge of the screen.
    "edge-gap": "false",
    **hidden_pane(),
}
# The look in NARROW_VALUES replaces only these, the values of the image. Another one is the
# client's choice and stays on every screen.
IMAGE_VALUES: dict[str, str] = {
    "window-frame": "Desk-Light",
    "title-font": "Inter Semi-Bold 10",
    "wallpaper": "/usr/share/backgrounds/desk/desk-light.png",
    "dock-theme": "'Desk'",
}

# A layout that does not name a setting leaves it as it is on the desktop.
PHONE_VALUES: dict[Mode, dict[str, str | None]] = {
    Mode.NARROW: NARROW_VALUES,
    Mode.PORTRAIT: {
        **NARROW_VALUES,
        "bar-height": "32",
        "clock": "%H:%M",
        "short-menu": "true",
        "terminal-font": "JetBrains Mono 10",
        "dock-icon": "44",
        "dock-zoom": "false",
        # A finger leaves no "pointer has left" behind: the name of the icon would stay.
        "dock-tooltips": "false",
    },
    Mode.LANDSCAPE: {
        **NARROW_VALUES,
        "bar-height": "28",
        "clock": "%H:%M",
        "short-menu": "true",
        "terminal-font": "JetBrains Mono 10",
        "dock-icon": "32",
        "dock-zoom": "false",
        "dock-tooltips": "false",
    },
}


def mode_for(screen: Screen) -> Mode:
    """Choose the layout by the size a person sees, not by raw pixels.

    Args:
        screen: The current X screen.

    Returns:
        The layout for this screen.
    """
    scale = max(screen.dpi, BASE_DPI) / BASE_DPI
    width, height = screen.width / scale, screen.height / scale
    if width < PHONE_WIDTH:
        return Mode.PORTRAIT
    if height < PHONE_HEIGHT:
        return Mode.LANDSCAPE
    return Mode.NARROW if width < NARROW_WIDTH else Mode.DESKTOP


def middle_of(work: Area, width: int, height: int) -> Area:
    """Return an area of this size in the middle of the free one."""
    return Area(work.x + (work.width - width) // 2, work.y + (work.height - height) // 2, width, height)


def ends_on(place: Area, screen: Screen) -> bool:
    """Tell whether the right and the lower edge of a window lie on the screen."""
    return place.x + place.width <= screen.width and place.y + place.height <= screen.height


def numbers(text: str | None) -> list[int]:
    """Return the integers after the first "=" of an xprop line."""
    if not text or "=" not in text:
        return []
    return [int(item) for item in re.findall(r"-?\d+", text.split("=", 1)[1])]


def run_command(args: list[str]) -> str | None:
    """Run a command.

    Args:
        args: Program and arguments.

    Returns:
        Its output, or None if it failed.
    """
    try:
        # A window title may hold any bytes.
        done = subprocess.run(
            args, capture_output=True, encoding="utf-8", errors="replace", timeout=10, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        LOG.warning("%s: %s", args[0], error)
        return None
    if done.returncode != 0:
        return None
    return done.stdout.strip()


@dataclass
class Settings:
    """Reads and writes the values of SETTINGS and remembers the client's own ones.

    Attributes:
        run: Runs a command.
        state_file: Where the state is kept.
        mode: The last layout whose values were written completely.
        pending: The layout being written now. If it is set at the start, the previous
            session was stopped half way and the values on the desktop are a mixture.
        saved: The client's desktop values while a phone layout is on.
        phone: What the client changed on a phone, for each phone layout.
    """

    run: Runner
    state_file: Path
    mode: Mode = Mode.DESKTOP
    pending: Mode | None = None
    saved: dict[str, str | None] = field(default_factory=dict)
    phone: dict[Mode, dict[str, str]] = field(default_factory=dict)

    def load(self) -> None:
        """Read the state left by the previous session."""
        try:
            state = json.loads(self.state_file.read_text(encoding="utf-8"))
            mode = Mode(state["mode"])
            pending = Mode(state["pending"]) if state.get("pending") else None
            saved = {name: value for name, value in state["saved"].items() if name in SETTINGS}
            phone = {
                Mode(layout): {name: value for name, value in values.items() if name in SETTINGS}
                for layout, values in state.get("phone", {}).items()
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return
        self.mode, self.pending, self.saved, self.phone = mode, pending, saved, phone

    def store(self) -> None:
        """Write the state in one step, so a crash cannot leave half a file."""
        state = {
            "mode": self.mode.value,
            "pending": self.pending.value if self.pending else None,
            "saved": self.saved,
            "phone": {mode.value: values for mode, values in self.phone.items()},
        }
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.state_file.with_suffix(".tmp")
        temporary.write_text(json.dumps(state), encoding="utf-8")
        temporary.replace(self.state_file)

    def read(self, name: str) -> str | None:
        """Return the current value, or None if it is not set.

        Raises:
            Unreadable: Nobody knows, also after a second attempt.
        """
        setting = SETTINGS[name]
        dock = setting.store == "gsettings"
        query = ["gsettings", "get", PLANK_SCHEMA] if dock else ["xfconf-query", "-c", setting.store, "-p"]
        for _ in range(2):
            value = self.run([*query, setting.path])
            if value is not None:
                return value
            if not dock and self.is_unset(setting):
                return None
        raise Unreadable(name)

    def is_unset(self, setting: Setting) -> bool:
        """Tell whether XFCE has no such value for certain."""
        return self.run(["desk-unset", setting.store, setting.path]) is not None

    def write(self, name: str, value: str | None) -> bool:
        """Set the value; None returns the default.

        Args:
            name: Key of SETTINGS.
            value: The new value.

        Returns:
            False if the value was not set or not removed. Removing one that is not there is no failure.
        """
        setting = SETTINGS[name]
        if setting.store == "gsettings":
            if value is None:
                return self.run(["gsettings", "reset", PLANK_SCHEMA, setting.path]) is not None
            return self.run(["gsettings", "set", PLANK_SCHEMA, setting.path, value]) is not None
        query = ["xfconf-query", "-c", setting.store, "-p", setting.path]
        if value is None:
            # The program itself does not hear about a failed reset.
            self.run([*query, "-r"])
            return self.is_unset(setting)
        return self.run([*query, "-n", "-t", setting.kind, "-s", value]) is not None

    def standard(self, mode: Mode) -> dict[str, str | None]:
        """Return what a narrow layout sets before the client changes anything in it."""
        values: dict[str, str | None] = dict(PHONE_VALUES[mode])
        for name, ours in IMAGE_VALUES.items():
            if self.saved.get(name) != ours:
                values[name] = self.saved.get(name)
        return values

    def adopt(self) -> set[str]:
        """Take the desktop values of settings that the image of the last session did not know.

        Returns:
            Their names: the narrow layout is on without them.
        """
        if self.mode is Mode.DESKTOP and self.pending is None:
            return set()
        fresh = SETTINGS.keys() - self.saved.keys()
        self.saved.update({name: self.read(name) for name in fresh})
        return fresh

    def remember(self, fresh: set[str]) -> None:
        """Keep what the client has now in the layout that is being left.

        Args:
            fresh: What adopt() has returned: these still have their desktop values.
        """
        current = {name: self.read(name) for name in SETTINGS.keys() - fresh}
        if self.mode is Mode.DESKTOP:
            self.saved = current
            return
        changed = self.phone.setdefault(self.mode, {})
        standard = self.standard(self.mode)
        for name, value in current.items():
            if name not in standard:
                self.saved[name] = value
            elif name in IMAGE_VALUES:
                # A wallpaper chosen on a phone is meant for every screen.
                if value not in (None, standard[name]):
                    self.saved[name] = value
            elif value == standard[name]:
                changed.pop(name, None)
            elif value is not None:
                changed[name] = value

    def switch(self, mode: Mode) -> None:
        """Go to another layout.

        Args:
            mode: The new layout.

        Raises:
            OSError: The state cannot be saved; then no value is changed.
            Unreadable: A value of the client cannot be noted; then no value is changed either.
        """
        before = self.pending, dict(self.saved)
        fresh = self.adopt()
        if mode is self.mode and self.pending is None and not fresh:
            if not self.state_file.exists():
                # check.sh reads the current layout from this file.
                self.store()
            return
        if self.pending is None:
            try:
                self.remember(fresh)
            except Unreadable:
                self.saved = before[1]
                raise
        # First the state, then the values: after a stop at any point the next start knows
        # that the values are a mixture, does not remember them and writes them again.
        self.pending = mode
        try:
            self.store()
        except OSError:
            self.pending, self.saved = before
            raise
        values: dict[str, str | None] = dict(self.saved)
        if mode is not Mode.DESKTOP:
            values = {**self.saved, **self.standard(mode), **self.phone.get(mode, {})}
        failed = [name for name, value in values.items() if not self.write(name, value)]
        if failed:
            LOG.warning("%s is not complete, not set: %s", mode.value, ", ".join(failed))
            return
        self.mode, self.pending = mode, None
        if mode is Mode.DESKTOP:
            self.saved = {}
        self.store()


class Kind(Enum):
    """What a window is for the layout."""

    PROGRAM = "program"
    DIALOG = "dialog"
    OTHER = "other"


@dataclass(frozen=True)
class Home:
    """What a window was before its first change here.

    Attributes:
        area: The corner of its frame and its size without the frame.
        maximised: The client or the program itself had maximised it.
        screen: The wide screen where the client had it; None if it was opened on a narrow one.
    """

    area: Area
    maximised: bool
    screen: Screen | None


@dataclass
class Windows:
    """Maximises windows on a narrow screen and puts them back on a wide one.

    Attributes:
        handled: Windows already fitted to the current screen.
        homes: Windows changed here and not put back yet.
        screen: The current screen.
        wide: Windows that were open when the last wide screen was left, and that screen.
        away: Windows that wait until they are neither minimised nor full-screen.
        listed: What geometry() returned when `seen` was written.
        seen: Where the windows stood on the wide screen, without the maximised ones.
    """

    run: Runner
    handled: set[str] = field(default_factory=set)
    homes: dict[str, Home] = field(default_factory=dict)
    screen: Screen | None = None
    wide: dict[str, Screen] = field(default_factory=dict)
    away: set[str] = field(default_factory=set)
    listed: dict[str, Area] = field(default_factory=dict)
    seen: dict[str, Area] = field(default_factory=dict)
    pause: Callable[[float], None] = time.sleep

    def geometry(self) -> dict[str, Area]:
        """Return all managed windows and their places."""
        result: dict[str, Area] = {}
        for line in (self.run(["wmctrl", "-l", "-G"]) or "").splitlines():
            parts = line.split(None, 7)
            if len(parts) < 7:
                continue
            x, y, width, height = (int(item) for item in parts[2:6])
            result[parts[0]] = Area(x, y, width, height)
        return result

    def kind(self, window: str) -> Kind:
        """Tell a program window from a dialog and from a panel or the desktop."""
        names = ["_NET_WM_WINDOW_TYPE", "WM_TRANSIENT_FOR", "WM_CLASS"]
        text = self.run(["xprop", "-id", window, *names])
        if text is None:
            return Kind.OTHER
        if SETTINGS_CLASS in text.lower() and "WM_TRANSIENT_FOR(WINDOW)" not in text:
            return Kind.PROGRAM  # it calls itself a dialog, but a person opens it from the dock
        if "_NET_WM_WINDOW_TYPE_DIALOG" in text:
            return Kind.DIALOG
        if "_NET_WM_WINDOW_TYPE_NORMAL" in text or "_NET_WM_WINDOW_TYPE(ATOM)" not in text:
            return Kind.DIALOG if "WM_TRANSIENT_FOR(WINDOW)" in text else Kind.PROGRAM
        return Kind.OTHER

    def state(self, window: str) -> str:
        """Return the names of the states of the window."""
        return self.run(["xprop", "-id", window, "_NET_WM_STATE"]) or ""

    def is_maximised(self, window: str) -> bool:
        """Tell whether the window is maximised, for this screen or for an earlier one."""
        state = self.state(window)
        return "MAXIMIZED_VERT" in state and "MAXIMIZED_HORZ" in state

    def is_away(self, window: str) -> bool:
        """Tell whether the window is minimised or covers the whole screen by its own wish."""
        state = self.state(window)
        return "_NET_WM_STATE_HIDDEN" in state or "_NET_WM_STATE_FULLSCREEN" in state

    def sides(self, window: str) -> list[int]:
        """Return the width of the frame on the left, on the right, at the top and at the bottom."""
        sides = numbers(self.run(["xprop", "-id", window, "_NET_FRAME_EXTENTS"]))[:4]
        return sides if len(sides) == 4 else [0, 0, 0, 0]

    def frame(self, window: str) -> tuple[int, int]:
        """Return the width and the height that the frame adds to the window."""
        left, right, top, bottom = self.sides(window)
        return left + right, top + bottom

    def change(self, window: str, action: str) -> None:
        """Add or remove the maximised state."""
        self.run(["wmctrl", "-i", "-r", window, "-b", f"{action},maximized_vert,maximized_horz"])

    def place(self, window: str, area: Area) -> None:
        """Move and resize the window together with its frame.

        Args:
            window: The window.
            area: Where the frame goes.
        """
        wide, high = self.frame(window)
        value = f"0,{area.x},{area.y},{area.width - wide},{area.height - high}"
        self.run(["wmctrl", "-i", "-r", window, "-e", value])

    def waiting(self, narrow: bool) -> list[str]:
        """Return the windows to fit to a narrow screen, or to put back on a wide one.

        A minimised or full-screen window is left for later: it goes to `away`, and watch()
        listens to its state.
        """
        current = self.geometry().keys()
        self.handled &= current
        self.homes = {window: home for window, home in self.homes.items() if window in current}
        todo = current - self.handled if narrow else self.homes.keys()
        self.away = {window for window in todo if self.is_away(window)}
        return [window for window in todo if window not in self.away]

    def screen_changed(self, screen: Screen, wide: Screen | None) -> None:
        """Forget which windows fit: they did so on another screen.

        Args:
            screen: The new screen.
            wide: The screen that is left, if it was a wide one.
        """
        self.screen = screen
        self.handled.clear()
        if wide is not None:
            self.wide = dict.fromkeys(self.geometry(), wide)

    def look(self, unchanged: Callable[[], bool]) -> None:
        """Note where the windows of a wide screen are.

        xfwm4 answers a smaller screen before anybody hears of it: it leaves only as much of a window
        on it as the title bar is high, so x = 438 becomes 364 on a screen of 392. A little later the
        terminal shrinks together with its font. What is seen then is not the choice of the client.

        Args:
            unchanged: Tells whether the screen is still the one handled last. It is asked after the
                look, and only if a window has moved.
        """
        places = self.geometry()
        if places == self.listed:
            return
        seen = {
            window: self.corner(window, area)
            for window, area in places.items()
            if not self.is_maximised(window)
        }
        if unchanged():
            self.listed, self.seen = places, seen

    def corner(self, window: str, area: Area) -> Area:
        """Turn a line of geometry() into the place of the frame: wmctrl counts it twice."""
        left, _, top, _ = self.sides(window)
        return Area(area.x - 2 * left, area.y - 2 * top, area.width, area.height)

    def remember(self, window: str, area: Area) -> None:
        """Keep the size and the place the window has before its first change here.

        Args:
            window: The window. If it is maximised, it stops being so: only then its own size shows.
            area: Its line in geometry().
        """
        if window in self.homes:
            return
        maximised = self.is_maximised(window)
        if maximised:
            self.change(window, "remove")
            self.pause(0.3)
            area = self.geometry().get(window, area)
        corner = None if maximised else self.seen.get(window)
        corner = corner or self.corner(window, area)
        self.homes[window] = Home(corner, maximised, self.wide.get(window))

    def hold(self, work: Area) -> None:
        """Note the windows that a smaller wide screen cuts off: restore() puts them inside.

        A window that hung over the edge of the old screen was put there by the client and stays.

        Args:
            work: The free area of the new screen.
        """
        for window in self.geometry().keys() & self.seen.keys() - self.homes.keys():
            area, old = self.seen[window], self.wide.get(window)
            if old is None or old == self.screen:
                continue
            wide, high = self.frame(window)
            place = Area(area.x, area.y, area.width + wide, area.height + high)
            inside = place.x + place.width <= work.x + work.width and place.y + place.height <= work.y + work.height
            if inside or not ends_on(place, old):
                continue
            if self.kind(window) is not Kind.OTHER and not self.is_maximised(window):
                self.homes[window] = Home(area, False, old)

    def fit(self, windows: list[str], work: Area) -> None:
        """Fit each window once; if the client shrinks it later, it stays so on this screen.

        Args:
            windows: What waiting() has returned.
            work: The free area between the bar and the dock.
        """
        places = self.geometry()
        for window in windows:
            self.handled.add(window)
            if window not in places:
                continue
            kind = self.kind(window)
            if kind is Kind.OTHER:
                continue
            self.remember(window, places[window])
            if kind is Kind.DIALOG:
                # Its own size, not the one that the keyboard of a phone has left.
                self.place(window, self.centred(window, self.homes[window].area, work))
            else:
                self.maximise(window, places[window], work)

    def centred(self, window: str, size: Area, work: Area) -> Area:
        """Return the middle of the free area for a window of this size, or all of it."""
        wide, high = self.frame(window)
        return middle_of(work, min(size.width + wide, work.width), min(size.height + high, work.height))

    def maximise(self, window: str, area: Area, work: Area) -> None:
        """Make the window fill the free area of this very screen."""
        if self.is_maximised(window):
            wide, high = self.frame(window)
            gaps = work.width - area.width - wide, work.height - area.height - high
            # Larger than the free area is never good: the higher title bar of a narrow screen
            # may push the last lines of a window under the dock.
            if min(gaps) >= -EDGE_GAP and max(gaps) <= FIT_GAP:
                return
            # Maximised for an earlier screen: only a new request makes xfwm4 count again.
            self.change(window, "remove")
            self.pause(0.1)
        self.change(window, "add")
        self.pause(0.3)
        if not self.is_maximised(window) and not self.is_away(window):
            # xfwm4 refuses when the minimum size is larger than the free area.
            self.place(window, work)

    def last_settings_size(self) -> Area:
        """Return the size Settings had on a computer: the client's own or the usual one."""
        sizes = []
        for side, usual in zip(("width", "height"), SETTINGS_SIZE, strict=True):
            own = self.run(["xfconf-query", "-c", SETTINGS_CLASS, "-p", f"/last/window-{side}"]) or ""
            sizes.append(int(own) if own.isdigit() else usual)
        return Area(0, 0, *sizes)

    def wide_place(self, window: str, home: Home, work: Area) -> Area:
        """Return where the window goes on a wide screen."""
        area = home.area
        if home.screen is None:
            if SETTINGS_CLASS in (self.run(["xprop", "-id", window, "WM_CLASS"]) or "").lower():
                return self.centred(window, self.last_settings_size(), work)
            if self.kind(window) is Kind.DIALOG:
                return self.centred(window, area, work)
            # Born on a narrow screen: often of its size and glued to its corner.
            if area.width < PHONE_WIDTH or area.height < STRIP_HEIGHT or area.x <= work.x + EDGE_GAP:
                return middle_of(work, min(1040, work.width * 3 // 4), min(700, work.height * 7 // 8))
        wide, high = self.frame(window)
        place = Area(area.x, area.y, area.width + wide, area.height + high)
        right, bottom = work.x + work.width, work.y + work.height
        if home.screen != self.screen:
            large = place.width > work.width or place.height > work.height
            cut = home.screen is not None and ends_on(place, home.screen)
            cut = cut and (place.x + place.width > right or place.y + place.height > bottom)
            if large or cut or place.x >= right or place.y >= bottom:
                return self.centred(window, area, work)
        return place

    def restore(self, windows: list[str], work: Area) -> None:
        """Undo fit() and give a normal size to windows born on a narrow screen.

        Args:
            windows: What waiting() has returned.
            work: The free area between the bar and the dock.
        """
        for window in windows:
            self.change(window, "remove")
        self.pause(0.3)
        for window in windows:
            home = self.homes.pop(window)
            self.place(window, self.wide_place(window, home, work))
            if home.maximised:
                self.change(window, "add")


class Dock:
    """Starts and stops Plank."""

    def __init__(self, run: Runner) -> None:
        """Remember how to run commands."""
        self.run = run
        self.process: subprocess.Popen[bytes] | None = None

    def stop(self) -> None:
        """Stop Plank and wait until it is gone."""
        user = str(os.getuid())
        self.run(["pkill", "-u", user, "-x", "plank"])
        if self.process is not None:
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            self.process = None
        for _ in range(20):
            if self.run(["pgrep", "-u", user, "-x", "plank"]) is None:
                return
            time.sleep(0.1)

    def start(self) -> None:
        """Start Plank in the background."""
        try:
            self.process = subprocess.Popen(
                ["plank"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            LOG.error("plank: %s", error)


def spy(target: list[str], *names: str) -> subprocess.Popen[bytes]:
    """Start xprop, which writes a line whenever one of these properties changes."""
    command = ["xprop", *target, "-spy", *names]
    return subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)


def hush(events: subprocess.Popen[bytes]) -> None:
    """End what spy() has started."""
    with events:
        events.kill()


@dataclass
class Layout:
    """Joins the parts and reacts to screen changes."""

    run: Runner
    settings: Settings
    windows: Windows
    dock: Dock
    screen: Screen | None = None
    narrow: bool = False
    pause: Callable[[float], None] = time.sleep

    def read_screen(self) -> Screen | None:
        """Return the current screen, or None if it cannot be read."""
        size = numbers(self.run(["xprop", "-root", "_NET_DESKTOP_GEOMETRY"]))
        if len(size) < 2 or min(size[:2]) <= 0:
            return None
        dpi = self.run(["xfconf-query", "-c", "xsettings", "-p", "/Xft/DPI"]) or ""
        return Screen(size[0], size[1], int(dpi) if dpi.isdigit() and int(dpi) > 0 else BASE_DPI)

    def work_area(self) -> Area:
        """Return the free area once it has stopped changing."""
        previous: list[int] = []
        for _ in range(12):
            current = numbers(self.run(["xprop", "-root", "_NET_WORKAREA"]))[:4]
            if len(current) == 4 and current == previous:
                break
            previous = current
            self.pause(0.25)
        if len(previous) == 4:
            return Area(*previous)
        screen = self.screen or Screen(1280, 720)
        return Area(0, 0, screen.width, screen.height)

    def sync(self) -> None:
        """Bring the desktop in line with the screen and the open windows."""
        screen = self.read_screen()
        if screen is not None and screen != self.screen:
            self.windows.screen_changed(screen, None if self.narrow else self.screen)
            self.screen = screen
            self.apply(screen)
            if not self.narrow:
                self.windows.hold(self.work_area())
        windows = self.windows.waiting(self.narrow)
        if windows:
            change = self.windows.fit if self.narrow else self.windows.restore
            change(windows, self.work_area())

    def look(self) -> None:
        """Note the places of the windows, unless the screen is narrow or has just changed."""
        if not self.narrow and self.screen is not None:
            self.windows.look(lambda: self.read_screen() == self.screen)

    def apply(self, screen: Screen) -> None:
        """Switch the layout and restart the dock.

        Args:
            screen: The new screen.
        """
        mode = mode_for(screen)
        self.narrow = mode is not Mode.DESKTOP
        LOG.info("screen %s -> %s%s", screen, mode.value, ", windows fill it" if self.narrow else "")
        try:
            self.dock.stop()
            self.settings.switch(mode)
            # Without the dock the work area is honest: only the bar and the edge gap are out.
            self.work_area()
        except Exception:
            # Not repeated until the next screen change: the dock would blink without end.
            LOG.exception("layout %s is not complete", mode.value)
        self.dock.start()
        self.pause(1.0)

    def note(self) -> None:
        """Do what look() does; an error in it must not end the watcher."""
        try:
            self.look()
        except Exception:
            LOG.exception("the places of the windows are not noted")

    def watch(self) -> None:
        """Wait for X events until the X server goes away."""
        root = spy(["-root"], "_NET_DESKTOP_GEOMETRY", "_NET_CLIENT_LIST", "_NET_ACTIVE_WINDOW")
        spies: dict[str, subprocess.Popen[bytes]] = {}
        changed_at: float | None = None
        try:
            while True:
                idle = None if self.narrow else LOOK_SECONDS
                timeout = idle if changed_at is None else SETTLE_SECONDS
                heard = [root.stdout, *(events.stdout for events in spies.values() if not events.stdout.closed)]
                readable, _, _ = select.select(heard, [], [], timeout)
                for stream in readable:
                    if os.read(stream.fileno(), 65536):
                        continue
                    if stream is root.stdout:
                        return
                    # The window is gone. Its entry stays until sync() sees that: no endless restarts.
                    stream.close()
                if readable:
                    if changed_at is None:
                        self.note()
                    changed_at = changed_at or time.monotonic()
                    if time.monotonic() - changed_at < MAX_WAIT_SECONDS:
                        continue
                elif changed_at is None:
                    self.note()
                    continue
                changed_at = None
                try:
                    self.sync()
                    self.look()
                    for window in spies.keys() - self.windows.away:
                        hush(spies.pop(window))
                    for window in self.windows.away - spies.keys():
                        # It writes the present state at once, so a change before its start is not lost.
                        spies[window] = spy(["-id", window], "_NET_WM_STATE")
                except Exception:
                    # Nobody restarts the watcher: one bad pass must not end it.
                    LOG.exception("this pass failed")
        finally:
            for events in (root, *spies.values()):
                hush(events)


def main() -> None:
    """Set up logging and run the watcher."""
    state = Path.home() / ".local/state/desk"
    handler: logging.Handler = logging.StreamHandler()
    try:
        state.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(state / "layout.log", maxBytes=100_000, backupCount=1)
    except OSError:
        # A full disk must not cost the client the dock: this process starts it.
        pass
    logging.basicConfig(level=logging.INFO, handlers=[handler], format="%(asctime)s %(levelname)s %(message)s")
    if "files-pane" not in NARROW_VALUES:
        LOG.warning("no name for a hidden side pane in Thunar: Files keep it on a phone")
    settings = Settings(run_command, state / "layout.json")
    settings.load()
    layout = Layout(run_command, settings, Windows(run_command), Dock(run_command))
    layout.watch()


if __name__ == "__main__":
    main()
