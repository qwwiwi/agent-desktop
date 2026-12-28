"""Tests of the screen layout watcher against a fake X desktop (no X server needed)."""

import errno
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SOURCE = Path(__file__).parent.parent / "rootfs/usr/local/lib/desk/desk_layout.py"
_spec = importlib.util.spec_from_file_location("desk_layout", SOURCE)
assert _spec is not None and _spec.loader is not None
layout = importlib.util.module_from_spec(_spec)
sys.modules["desk_layout"] = layout
_spec.loader.exec_module(layout)

Mode, Screen = layout.Mode, layout.Screen


WALLPAPER = "/backdrop/screen0/monitorscreen/workspace0/last-image"
OUR_WALLPAPER = "/usr/share/backgrounds/desk/desk-light.png"
PHONE_WALLPAPER = "/usr/share/backgrounds/desk/desk-phone.png"
SETTINGS_WIDTH, SETTINGS_HEIGHT = "/last/window-width", "/last/window-height"


class Stopped(BaseException):
    """The container is stopped: nothing after this line runs, no handler catches it."""


class FakeDesktop:
    """Answers the commands of the watcher like xfwm4, xfconf and gsettings do."""

    def __init__(self) -> None:
        """Start as a wide screen with the client's own dock size."""
        self.size = (1440, 900)
        self.values: dict[str, str] = {
            "/panels/panel-1/size": "28",
            "/panels/panel-2/enable-struts": "true",
            "/plugins/plugin-12/digital-time-format": "%a %-d %b  %H:%M",
            "/font-name": "JetBrains Mono 12",
            "/general/theme": "Desk-Light",
            "/general/title_font": "Inter Semi-Bold 10",
            WALLPAPER: OUR_WALLPAPER,
            "icon-size": "56",
            "zoom-enabled": "true",
            "tooltips-enabled": "true",
            "theme": "'Desk'",
            "alignment": "'center'",
        }
        self.windows: dict[str, dict[str, object]] = {}
        # What happens to a command that sets a value: "work", "stop" or "fail".
        self.writes = "work"
        # How many of them still work before that.
        self.spared = 0
        # Values the settings service does not answer about, and whether it resets one when asked.
        self.silent: set[str] = set()
        self.resets = True

    def add(self, window: str, area: tuple[int, int, int, int], **extra: object) -> None:
        """Open a window."""
        self.windows[window] = {
            "area": area,
            "max": False,
            "type": "NORMAL",
            "stubborn": False,
            "least": 0,
            "state": "",
            "parent": False,
            "program": "mousepad",
            "frame": (0, 0, 0, 0),
            **extra,
        }

    def work(self) -> tuple[int, int, int, int]:
        """Return the area between the bar and the dock."""
        return (0, 28, self.size[0], self.size[1] - 120)

    def __call__(self, args: list[str]) -> str | None:
        """Answer one command."""
        if self.writes != "work" and ("-s" in args or args[1] == "set"):
            if not self.spared:
                if self.writes == "stop":
                    raise Stopped
                return None
            self.spared -= 1
        return getattr(self, args[0].replace("-", "_"))(args)

    def xprop(self, args: list[str]) -> str:
        """Root and window properties."""
        if args[1] == "-root":
            if args[2] == "_NET_DESKTOP_GEOMETRY":
                return f"_NET_DESKTOP_GEOMETRY(CARDINAL) = {self.size[0]}, {self.size[1]}"
            return f"_NET_WORKAREA(CARDINAL) = {', '.join(map(str, self.work()))}"
        window = self.windows[args[2]]
        if args[3] == "_NET_WM_STATE":
            full = "_NET_WM_STATE_MAXIMIZED_VERT, _NET_WM_STATE_MAXIMIZED_HORZ"
            return f"_NET_WM_STATE(ATOM) = {full if window['max'] else ''} {window['state']}"
        if args[3] == "WM_CLASS":
            return f'WM_CLASS(STRING) = "{window["program"]}"'
        if args[3] == "_NET_FRAME_EXTENTS":
            return f"_NET_FRAME_EXTENTS(CARDINAL) = {', '.join(map(str, window['frame']))}"
        parent = "WM_TRANSIENT_FOR(WINDOW): window id # 0x1" if window["parent"] else "WM_TRANSIENT_FOR:  not found."
        program = f'WM_CLASS(STRING) = "{window["program"]}"'
        return f"_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_{window['type']}\n{parent}\n{program}"

    def listed(self, window: dict[str, object]) -> tuple[int, int, int, int]:
        """The area is the corner of the frame and the size inside it; wmctrl adds the frame twice."""
        x, y, width, height = window["area"]
        left, _, top, _ = window["frame"]
        return x + 2 * left, y + 2 * top, width, height

    def wmctrl(self, args: list[str]) -> str:
        """Window list, state and place."""
        if args[1] == "-l":
            return "\n".join(
                f"{name}  0 {' '.join(map(str, self.listed(window)))} host Some title with spaces"
                for name, window in self.windows.items()
            )
        window = self.windows[args[3]]
        if args[4] == "-b":
            fits = not window["stubborn"] and self.work()[3] >= int(str(window["least"]))
            if args[5].startswith("add") and fits and not window["max"]:
                window.update(max=True, old=window["area"], area=self.work())
            elif args[5].startswith("remove") and window["max"]:
                window.update(max=False, area=window.get("old", window["area"]))
        else:
            window["area"] = tuple(int(item) for item in args[5].split(",")[1:])
        return ""

    def xfconf_query(self, args: list[str]) -> str | None:
        """XFCE settings."""
        path = args[4]
        if "-s" in args:
            self.values[path] = args[args.index("-s") + 1]
        elif "-r" in args:
            if self.resets:
                self.values.pop(path, None)
            return ""  # the program does not hear about a failure
        elif path in self.silent:
            return None
        return self.values.get(path)

    def desk_unset(self, args: list[str]) -> str | None:
        """Tell for certain that a value is not set."""
        return None if args[2] in self.silent or args[2] in self.values else ""

    def gsettings(self, args: list[str]) -> str | None:
        """Dock settings."""
        if args[1] == "set":
            self.values[args[3]] = args[4]
        elif args[3] in self.silent:
            return None
        return self.values.get(args[3])


class FakeDock:
    """Counts dock restarts."""

    def __init__(self) -> None:
        """Nothing started yet."""
        self.starts = 0
        self.running = False

    def stop(self) -> None:
        """Remember that the dock is gone."""
        self.running = False

    def start(self) -> None:
        """Count."""
        self.starts += 1
        self.running = True


class ModeTest(unittest.TestCase):
    """The choice of the layout."""

    def test_sizes_from_the_brief(self) -> None:
        self.assertIs(layout.mode_for(Screen(1440, 900)), Mode.DESKTOP)
        self.assertIs(layout.mode_for(Screen(390, 844)), Mode.PORTRAIT)
        self.assertIs(layout.mode_for(Screen(844, 390)), Mode.LANDSCAPE)

    def test_dense_phone_screen_is_still_a_phone(self) -> None:
        self.assertIs(layout.mode_for(Screen(1170, 2532, dpi=288)), Mode.PORTRAIT)
        self.assertIs(layout.mode_for(Screen(2880, 1800, dpi=192)), Mode.DESKTOP)


class WatcherTest(unittest.TestCase):
    """Whole transitions through the fake desktop."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "layout.json"
        self.desktop = FakeDesktop()
        self.start()

    def start(self) -> None:
        """Create the watcher as a new session does."""
        settings = layout.Settings(self.desktop, self.state)
        settings.load()
        windows = layout.Windows(self.desktop, pause=lambda _: None)
        self.dock = FakeDock()
        self.watcher = layout.Layout(self.desktop, settings, windows, self.dock, pause=lambda _: None)

    def resize(self, width: int, height: int) -> None:
        """Change the screen and let the watcher react."""
        self.desktop.size = (width, height)
        self.watcher.sync()

    def test_desktop_start_changes_no_settings(self) -> None:
        before = dict(self.desktop.values)
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)
        self.assertEqual(self.dock.starts, 1)
        state = json.loads(self.state.read_text())
        self.assertEqual((state["mode"], state["saved"]), ("desktop", {}))

    def test_client_values_come_back_after_phone(self) -> None:
        before = dict(self.desktop.values)
        self.resize(1440, 900)
        self.resize(390, 844)
        self.assertEqual(self.desktop.values["icon-size"], "44")
        self.assertEqual(self.desktop.values["/plugins/plugin-20/compact-mode"], "true")
        self.resize(844, 390)
        self.assertEqual(self.desktop.values["/panels/panel-2/enable-struts"], "false")
        self.resize(1440, 900)
        # 56 is the client's own size; compact-mode was not set and is unset again.
        self.assertEqual(self.desktop.values, before)

    def test_names_of_dock_icons_are_not_shown_on_a_phone(self) -> None:
        for size, shown in (((390, 844), "false"), ((844, 390), "false"), ((820, 1000), "true"), ((1440, 900), "true")):
            with self.subTest(size):
                self.resize(*size)
                self.assertEqual(self.desktop.values["tooltips-enabled"], shown)

    def test_dock_is_a_system_bar_under_the_windows_on_every_narrow_screen(self) -> None:
        dock = ("theme", "alignment", "/panels/panel-2/enable-struts")
        for size, look in (
            ((592, 850), ("'Desk-Bar'", "'fill'", "false")),
            ((844, 390), ("'Desk-Bar'", "'fill'", "false")),
            ((820, 1000), ("'Desk-Bar'", "'fill'", "false")),
            ((1440, 900), ("'Desk'", "'center'", "true")),
        ):
            with self.subTest(size):
                self.resize(*size)
                self.assertEqual(tuple(self.desktop.values[name] for name in dock), look)

    def test_dock_theme_of_the_client_stays_on_a_phone(self) -> None:
        self.desktop.values["theme"] = "'Transparent'"
        self.resize(592, 850)
        self.assertEqual(self.desktop.values["theme"], "'Transparent'")
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values["theme"], "'Transparent'")

    def test_files_open_without_the_side_pane_on_a_narrow_screen(self) -> None:
        hidden = {"files-pane": "THUNAR_SIDEPANE_TYPE_HIDDEN_SHORTCUTS"}
        narrow = {mode: {**values, **hidden} for mode, values in layout.PHONE_VALUES.items()}
        pane = "/last-side-pane"
        # The client chose nothing on the computer, or the tree.
        for own in (None, "THUNAR_SIDEPANE_TYPE_TREE"):
            with self.subTest(own), mock.patch.object(layout, "PHONE_VALUES", narrow):
                self.desktop.values.pop(pane, None)
                if own:
                    self.desktop.values[pane] = own
                self.resize(1440, 900)
                for width, height in ((592, 850), (844, 390), (820, 1000)):
                    self.resize(width, height)
                    self.assertEqual(self.desktop.values[pane], hidden["files-pane"])
                self.resize(1440, 900)
                self.assertEqual(self.desktop.values.get(pane), own)

    def test_hidden_side_pane_is_named_as_this_thunar_names_it(self) -> None:
        folder = self.state.parent
        script, program = folder / "thunar", folder / "thunar-real"
        script.write_text("#!/bin/bash\nexec thunar-real\n")
        name = b"THUNAR_SIDEPANE_TYPE_"
        for names, value in (
            ((b"SHORTCUTS", b"TREE", b"HIDDEN"), "THUNAR_SIDEPANE_TYPE_HIDDEN"),
            ((b"TREE", b"HIDDEN_TREE", b"HIDDEN_SHORTCUTS"), "THUNAR_SIDEPANE_TYPE_HIDDEN_SHORTCUTS"),
        ):
            program.write_bytes(b"\x7fELF\0" + b"\0".join(name + item for item in names) + b"\0\xff")
            for places in ((program, script), (folder / "nothing", script, program)):
                with self.subTest(value):
                    self.assertEqual(layout.hidden_pane(places), {"files-pane": value})
        # An older or a newer Thunar without such a value: Files stay as they are.
        self.assertEqual(layout.hidden_pane((script,)), {})

    def test_restart_on_a_phone_keeps_the_desktop_values(self) -> None:
        before = dict(self.desktop.values)
        self.resize(390, 844)
        self.start()
        self.resize(390, 844)
        self.assertEqual(json.loads(self.state.read_text())["saved"]["dock-icon"], "56")
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)

    def test_changes_made_on_a_phone_survive_in_their_own_layout(self) -> None:
        before = dict(self.desktop.values)
        self.resize(390, 844)
        self.desktop.values.update({"/font-name": "JetBrains Mono 14", "icon-size": "60"})
        self.resize(844, 390)
        self.assertEqual(self.desktop.values["/font-name"], "JetBrains Mono 10")
        self.desktop.values["icon-size"] = "40"
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)
        self.start()
        self.resize(390, 844)
        self.assertEqual(self.desktop.values["/font-name"], "JetBrains Mono 14")
        self.assertEqual(self.desktop.values["icon-size"], "60")
        self.resize(844, 390)
        self.assertEqual(self.desktop.values["icon-size"], "40")

    def test_phone_changes_survive_a_restart_on_a_wide_screen(self) -> None:
        self.resize(390, 844)
        self.desktop.values["/font-name"] = "JetBrains Mono 14"
        self.start()
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values["/font-name"], "JetBrains Mono 12")
        self.resize(390, 844)
        self.assertEqual(self.desktop.values["/font-name"], "JetBrains Mono 14")

    def interrupted(self, way: str, width: int, height: int) -> None:
        """Resize while the container is being stopped, then start it again."""
        self.desktop.writes = way
        try:
            self.resize(width, height)
        except Stopped:
            pass
        self.desktop.writes = "work"
        self.start()

    def test_stop_while_desktop_values_are_restored(self) -> None:
        before = dict(self.desktop.values)
        # "fail": the settings service dies before the watcher does.
        for way in ("stop", "fail"):
            with self.subTest(way):
                self.resize(390, 844)
                self.interrupted(way, 1440, 900)
                self.resize(1440, 900)
                self.assertEqual(self.desktop.values, before)
                # The next visit from a phone must not take phone values for the client's own.
                self.resize(390, 844)
                self.assertEqual(self.desktop.values["icon-size"], "44")
                self.resize(1440, 900)
                self.assertEqual(self.desktop.values, before)

    def test_stop_while_phone_values_are_written(self) -> None:
        before = dict(self.desktop.values)
        self.resize(1440, 900)
        self.interrupted("stop", 390, 844)
        self.resize(390, 844)
        self.assertEqual(self.desktop.values["icon-size"], "44")
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)

    def test_full_disk_leaves_the_dock_and_the_desktop_values(self) -> None:
        before = dict(self.desktop.values)
        self.resize(1440, 900)
        full = OSError(errno.ENOSPC, "No space left on device")
        with (
            mock.patch.object(layout.Path, "write_text", side_effect=full),
            self.assertLogs("desk-layout", "ERROR"),
        ):
            self.resize(390, 844)
        self.assertTrue(self.dock.running)
        self.assertEqual(self.desktop.values, before)
        self.resize(844, 390)
        self.assertEqual(self.desktop.values["icon-size"], "32")
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)

    def test_error_in_one_pass_does_not_end_the_watcher(self) -> None:
        tools = self.state.parent / "bin"
        tools.mkdir()
        events = tools / "xprop"
        events.write_text("#!/bin/sh\necho one\nsleep 0.3\necho two\nsleep 0.3\n")
        events.chmod(0o755)
        passes = mock.Mock(side_effect=[RuntimeError("one bad pass"), None])
        with (
            mock.patch.dict(os.environ, {"PATH": f"{tools}:{os.environ['PATH']}"}),
            mock.patch.object(layout, "SETTLE_SECONDS", 0.05),
            mock.patch.object(self.watcher, "sync", passes),
            self.assertLogs("desk-layout", "ERROR"),
        ):
            self.watcher.watch()
        self.assertEqual(passes.call_count, 2)

    def test_output_that_is_not_utf8_is_not_an_error(self) -> None:
        code = r"import sys; sys.stdout.buffer.write(b'title \xff')"
        self.assertEqual(layout.run_command([sys.executable, "-c", code]), "title \ufffd")

    def test_dock_restarts_on_every_size_change_only(self) -> None:
        self.resize(1440, 900)
        self.resize(1440, 900)
        self.resize(1300, 800)
        self.assertEqual(self.dock.starts, 2)

    def test_windows_are_maximised_on_a_phone_and_restored(self) -> None:
        self.desktop.add("0x1", (100, 100, 1000, 600))
        self.desktop.add("0x2", (0, 0, 300, 200), type="DIALOG")
        self.resize(1440, 900)
        self.assertFalse(self.desktop.windows["0x1"]["max"])
        self.resize(390, 844)
        self.assertTrue(self.desktop.windows["0x1"]["max"])
        self.assertFalse(self.desktop.windows["0x2"]["max"])
        self.desktop.add("0x3", (0, 30, 380, 700))
        self.watcher.sync()
        self.assertTrue(self.desktop.windows["0x3"]["max"])
        self.resize(1440, 900)
        self.assertFalse(self.desktop.windows["0x1"]["max"])
        self.assertEqual(self.desktop.windows["0x1"]["area"], (100, 100, 1000, 600))
        self.assertEqual(self.desktop.windows["0x3"]["area"], (200, 77, 1040, 682))

    def test_window_glued_to_the_edge_by_a_phone_is_centred(self) -> None:
        self.resize(390, 844)
        self.desktop.add("0x1", (2, 256, 832, 485))
        self.watcher.sync()
        self.resize(1440, 900)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (200, 77, 1040, 682))

    def test_client_may_shrink_a_window_on_a_phone(self) -> None:
        self.desktop.add("0x1", (100, 100, 1000, 600))
        self.resize(390, 844)
        self.desktop.windows["0x1"]["max"] = False
        self.watcher.sync()
        self.assertFalse(self.desktop.windows["0x1"]["max"])

    def test_window_that_refuses_to_maximise_is_moved_into_view(self) -> None:
        self.desktop.add("0x1", (300, 300, 700, 600), stubborn=True)
        self.resize(390, 844)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (0, 28, 390, 724))

    def visit_phone(self) -> None:
        """Turn the phone, open and close its keyboard, then go back to the computer."""
        for width, height in ((592, 850), (904, 400), (904, 230), (904, 400), (592, 850), (1440, 900)):
            self.resize(width, height)

    def test_windows_have_their_size_and_place_after_the_keyboard_of_a_phone(self) -> None:
        self.resize(1440, 900)
        frame = (1, 1, 28, 1)
        areas = {
            "0x1": (300, 120, 760, 500),
            "0x2": (350, 200, 700, 460),
            "0x3": (0, 28, 500, 400),  # narrow and in the corner, but by the client's wish
            "0x4": (200, 150, 700, 720),  # its end lies under the dock
        }
        for window, area in areas.items():
            kind = "DIALOG" if window == "0x2" else "NORMAL"
            self.desktop.add(window, area, least=200, type=kind, frame=frame)
        for _ in range(2):
            self.visit_phone()
            for window, area in areas.items():
                with self.subTest(window):
                    self.assertEqual(self.desktop.windows[window]["area"], area)
                    self.assertFalse(self.desktop.windows[window]["max"])

    def test_place_is_the_one_before_xfwm4_shrinks_the_window_itself(self) -> None:
        """Measured on xfwm4 4.20: 1042x640 at 190, 90 became 834x524 in the corner before fit()."""
        self.resize(1440, 900)
        self.desktop.add("0x1", (190, 90, 1042, 640), frame=(1, 1, 28, 1))
        self.watcher.look()  # watch() does this while the screen is wide
        self.desktop.windows["0x1"].update(area=(0, 90, 834, 524), frame=(1, 1, 52, 1))
        self.resize(592, 850)
        self.desktop.windows["0x1"]["frame"] = (1, 1, 28, 1)
        self.resize(1440, 900)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (190, 90, 1042, 640))

    def test_dialog_leaves_the_strip_when_the_keyboard_is_closed(self) -> None:
        self.resize(592, 850)
        self.desktop.add("0x1", (20, 100, 500, 460), type="DIALOG")
        self.watcher.sync()
        self.resize(904, 230)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (202, 28, 500, 110))
        self.resize(592, 850)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (46, 163, 500, 460))
        self.resize(1440, 900)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (470, 188, 500, 460))

    def test_window_the_client_maximised_survives_the_keyboard(self) -> None:
        self.resize(1440, 900)
        self.desktop.add("0x1", self.desktop.work(), max=True, old=(300, 120, 760, 500), least=200)
        self.visit_phone()
        self.assert_covers_the_screen("0x1")
        self.assertEqual(self.desktop.windows["0x1"]["old"], (300, 120, 760, 500))

    def test_window_too_large_for_another_computer_is_put_inside(self) -> None:
        self.resize(1920, 1080)
        self.desktop.add("0x1", (100, 100, 1500, 900))
        self.resize(592, 850)
        self.resize(1024, 768)
        self.assertEqual(self.desktop.windows["0x1"]["area"], self.desktop.work())

    def test_window_does_not_hang_over_the_edge_of_a_smaller_computer(self) -> None:
        """The desktop starts with 1920x1080, then the client's laptop opens it."""
        for way in ([(1440, 900)], [(592, 850), (1440, 900)]):
            with self.subTest(way):
                self.start()
                self.resize(1920, 1080)
                self.desktop.windows.clear()
                frame = (1, 1, 28, 1)
                self.desktop.add("0x1", (435, 146, 1048, 640), frame=frame)
                self.desktop.add("0x2", (100, 100, 600, 400), frame=frame)  # fits on both
                self.desktop.add("0x3", (1700, 100, 600, 400), frame=frame)  # put over the edge by the client
                self.desktop.add("0x4", (900, 300, 900, 500), state="_NET_WM_STATE_HIDDEN", frame=frame)
                self.watcher.look()
                for width, height in way:
                    self.resize(width, height)
                self.assertEqual(self.desktop.windows["0x1"]["area"], (195, 83, 1048, 640))
                self.assertEqual(self.desktop.windows["0x2"]["area"], (100, 100, 600, 400))
                self.desktop.windows["0x4"]["state"] = ""
                self.watcher.sync()
                self.assertEqual(self.desktop.windows["0x4"]["area"], (269, 153, 900, 500))
                if len(way) == 1:
                    self.assertEqual(self.desktop.windows["0x3"]["area"], (1700, 100, 600, 400))
                    self.resize(1920, 1080)
                    self.assertEqual(self.desktop.windows["0x1"]["area"], (195, 83, 1048, 640))

    def test_window_maximised_on_a_big_computer_is_not_moved_on_a_smaller_one(self) -> None:
        self.resize(1920, 1080)
        self.desktop.add("0x1", self.desktop.work(), max=True, old=(300, 120, 760, 500))
        self.watcher.look()
        self.resize(1440, 900)
        self.assertTrue(self.desktop.windows["0x1"]["max"])

    def test_window_in_fullscreen_on_the_way_back_gets_its_place_when_it_leaves_it(self) -> None:
        self.resize(1440, 900)
        self.desktop.add("0x1", (300, 120, 760, 500))
        self.resize(592, 850)
        self.desktop.windows["0x1"]["state"] = "_NET_WM_STATE_FULLSCREEN"
        self.resize(1440, 900)
        self.assertEqual(self.watcher.windows.away, {"0x1"})
        self.desktop.windows["0x1"]["state"] = ""
        self.watcher.sync()
        self.assertEqual(self.desktop.windows["0x1"]["area"], (300, 120, 760, 500))
        self.assertEqual(self.watcher.windows.away, set())

    def assert_covers_the_screen(self, window: str) -> None:
        """The window is maximised and has the size of the free area of this very screen."""
        self.assertTrue(self.desktop.windows[window]["max"])
        self.assertEqual(self.desktop.windows[window]["area"], self.desktop.work())

    def test_window_squeezed_by_the_keyboard_fills_the_screen_again(self) -> None:
        # The strip of 906x110 from the owner's screenshot: the phone lies on its side with the
        # keyboard open, the window manager refuses to maximise into 110 px, the window is put
        # into that strip by hand. Then the phone is turned upright.
        self.desktop.add("0x1", (100, 100, 860, 500), least=200)
        self.resize(904, 230)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (0, 28, 904, 110))
        self.resize(592, 850)
        self.assert_covers_the_screen("0x1")

    def test_window_maximised_for_another_screen_is_fitted_again(self) -> None:
        self.desktop.add("0x1", (100, 100, 640, 500))
        self.resize(904, 400)
        self.resize(592, 850)
        self.assert_covers_the_screen("0x1")

    def test_window_shrunk_on_a_phone_is_maximised_by_the_next_screen(self) -> None:
        self.desktop.add("0x1", (100, 100, 640, 500))
        self.resize(592, 850)
        self.desktop.windows["0x1"].update(max=False, area=(0, 60, 640, 500))
        self.resize(592, 500)
        self.assert_covers_the_screen("0x1")

    def test_strip_does_not_come_back_on_a_wide_screen(self) -> None:
        self.resize(904, 230)
        self.desktop.add("0x1", (40, 60, 860, 110), least=200)
        self.watcher.sync()
        self.resize(1440, 900)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (200, 77, 1040, 682))

    def test_narrow_computer_window_gets_maximised_windows_and_keeps_the_desktop_layout(self) -> None:
        before = dict(self.desktop.values)
        self.desktop.add("0x1", (40, 60, 860, 500))
        self.resize(820, 1000)
        self.assert_covers_the_screen("0x1")
        changed = {name for name, value in self.desktop.values.items() if value != before[name]}
        bar = {"theme", "alignment", "/panels/panel-2/enable-struts"}
        self.assertEqual(changed, {"/general/theme", "/general/title_font", WALLPAPER} | bar)
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)
        self.assertFalse(self.desktop.windows["0x1"]["max"])
        self.assertEqual(self.desktop.windows["0x1"]["area"], (40, 60, 860, 500))

    def test_window_the_client_maximised_on_a_computer_stays_maximised(self) -> None:
        self.desktop.add("0x1", (0, 28, 1440, 780), max=True)
        self.resize(1440, 900)
        self.resize(592, 850)
        self.assert_covers_the_screen("0x1")
        self.resize(1440, 900)
        self.assertTrue(self.desktop.windows["0x1"]["max"])

    def test_sign_in_page_in_fullscreen_is_not_touched_until_it_leaves_it(self) -> None:
        self.desktop.add("0x1", (0, 0, 592, 850), state="_NET_WM_STATE_FULLSCREEN")
        self.resize(592, 850)
        self.assertFalse(self.desktop.windows["0x1"]["max"])
        # desk.sh takes the full screen away and then raises a window: that is the next event.
        self.desktop.windows["0x1"].update(state="", area=(30, 60, 640, 500))
        self.watcher.sync()
        self.assert_covers_the_screen("0x1")

    def test_minimised_window_is_fitted_when_it_comes_back(self) -> None:
        self.desktop.add("0x1", (30, 60, 906, 110), state="_NET_WM_STATE_HIDDEN")
        self.resize(592, 850)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (30, 60, 906, 110))
        self.desktop.windows["0x1"]["state"] = ""
        self.watcher.sync()
        self.assert_covers_the_screen("0x1")

    def test_dialog_is_centred_and_not_larger_than_the_screen(self) -> None:
        self.desktop.add("0x1", (300, 500, 400, 300), type="DIALOG")
        self.desktop.add("0x2", (50, 50, 900, 1200), parent=True)
        self.desktop.add("0x3", (0, 0, 592, 32), type="DOCK")
        self.resize(592, 850)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (96, 243, 400, 300))
        self.assertEqual(self.desktop.windows["0x2"]["area"], self.desktop.work())
        self.assertEqual(self.desktop.windows["0x3"]["area"], (0, 0, 592, 32))
        self.assertFalse(any(window["max"] for window in self.desktop.windows.values()))

    def test_window_buttons_are_large_on_every_narrow_screen_only(self) -> None:
        for width, height, frame, wallpaper in (
            (1440, 900, "Desk-Light", OUR_WALLPAPER),
            (592, 850, "Desk-Light-Phone", PHONE_WALLPAPER),
            (844, 390, "Desk-Light-Phone", PHONE_WALLPAPER),
            (820, 1000, "Desk-Light-Phone", PHONE_WALLPAPER),
            (900, 1000, "Desk-Light", OUR_WALLPAPER),
        ):
            with self.subTest(f"{width}x{height}"):
                self.resize(width, height)
                self.assertEqual(self.desktop.values["/general/theme"], frame)
                self.assertEqual(self.desktop.values[WALLPAPER], wallpaper)

    def test_wallpaper_and_frame_of_the_client_stay_on_a_phone(self) -> None:
        self.desktop.values.update({WALLPAPER: "/config/cat.jpg", "/general/theme": "Default"})
        before = dict(self.desktop.values)
        self.resize(592, 850)
        self.assertEqual(self.desktop.values[WALLPAPER], "/config/cat.jpg")
        self.assertEqual(self.desktop.values["/general/theme"], "Default")
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)

    def test_wallpaper_chosen_on_a_phone_is_on_every_screen(self) -> None:
        self.resize(592, 850)
        self.desktop.values[WALLPAPER] = "/config/cat.jpg"
        for width, height in ((844, 390), (1440, 900), (592, 850)):
            self.resize(width, height)
            self.assertEqual(self.desktop.values[WALLPAPER], "/config/cat.jpg")

    def test_desktop_settings_changed_on_a_tablet_stay_on_a_computer(self) -> None:
        self.resize(820, 1000)
        self.desktop.values["icon-size"] = "64"
        self.resize(592, 850)
        self.assertEqual(self.desktop.values["icon-size"], "44")
        self.resize(820, 1000)
        self.assertEqual(self.desktop.values["icon-size"], "64")
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values["icon-size"], "64")

    def test_new_image_starts_on_a_phone_with_the_state_of_the_old_one(self) -> None:
        # The old image knew neither the frame nor the wallpaper: its state has no such names.
        before = dict(self.desktop.values)
        fresh = {name: before[name] for name in ("/general/theme", "/general/title_font", WALLPAPER)}
        for pending in (None, "phone-portrait"):
            with self.subTest(pending):
                self.resize(390, 844)
                state = json.loads(self.state.read_text())
                for name in ("window-frame", "title-font", "wallpaper"):
                    state["saved"].pop(name, None)
                state["pending"] = pending
                self.state.write_text(json.dumps(state))
                self.desktop.values.update(fresh)
                self.start()
                self.resize(390, 844)
                self.assertEqual(self.desktop.values["/general/theme"], "Desk-Light-Phone")
                self.start()
                self.resize(1440, 900)
                self.assertEqual(self.desktop.values, before)

    def test_stop_at_any_point_of_the_first_start_after_an_update_on_a_phone(self) -> None:
        self.desktop.values.update({SETTINGS_WIDTH: "900", SETTINGS_HEIGHT: "420"})
        before = dict(self.desktop.values)
        fresh = {
            "window-frame": "/general/theme",
            "title-font": "/general/title_font",
            "wallpaper": WALLPAPER,
            "settings-width": SETTINGS_WIDTH,
            "settings-height": SETTINGS_HEIGHT,
        }
        for spared in range(12):
            with self.subTest(f"{spared} values are written"):
                self.resize(390, 844)
                state = json.loads(self.state.read_text())
                for name in fresh:
                    state["saved"].pop(name, None)
                self.state.write_text(json.dumps(state))
                self.desktop.values.update({path: before[path] for path in fresh.values()})
                self.start()
                self.desktop.spared = spared
                self.interrupted("stop", 390, 844)
                self.resize(390, 844)
                self.assertEqual(self.desktop.values["/general/theme"], "Desk-Light-Phone")
                self.resize(1440, 900)
                self.assertEqual(self.desktop.values, before)

    def test_size_of_settings_on_a_phone_is_kept_apart(self) -> None:
        self.desktop.values.update({SETTINGS_WIDTH: "900", SETTINGS_HEIGHT: "420"})
        self.resize(1440, 900)
        self.resize(592, 850)
        # Settings is closed on the phone and writes its size there.
        self.desktop.values.update({SETTINGS_WIDTH: "592", SETTINGS_HEIGHT: "730"})
        self.start()
        self.resize(1440, 900)
        self.assertEqual((self.desktop.values[SETTINGS_WIDTH], self.desktop.values[SETTINGS_HEIGHT]), ("900", "420"))

    def test_settings_opened_on_a_phone_get_the_size_of_the_client_on_a_computer(self) -> None:
        self.desktop.values.update({SETTINGS_WIDTH: "900", SETTINGS_HEIGHT: "420"})
        self.resize(592, 850)
        self.desktop.add("0x1", (40, 100, 640, 480), program="xfce4-settings-manager", type="DIALOG")
        self.watcher.sync()
        self.resize(1440, 900)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (270, 208, 900, 420))

    def test_value_that_cannot_be_read_is_not_taken_for_an_absent_one(self) -> None:
        self.desktop.values.update({SETTINGS_WIDTH: "580", SETTINGS_HEIGHT: "640"})
        before = dict(self.desktop.values)
        for path in (SETTINGS_WIDTH, "/font-name", "icon-size"):
            with self.subTest(path):
                self.resize(1440, 900)
                self.desktop.silent = {path}
                self.resize(390, 844)
                self.assertTrue(self.dock.running)
                self.desktop.silent = set()
                # Nothing was changed without a complete note, so the next screen finds it all.
                self.resize(844, 390)
                self.assertEqual(json.loads(self.state.read_text())["saved"]["settings-width"], "580")
                self.assertEqual(self.desktop.values["icon-size"], "32")
                self.resize(1440, 900)
                self.assertEqual(self.desktop.values, before)

    def test_value_unreadable_on_the_way_back_costs_nothing(self) -> None:
        before = dict(self.desktop.values)
        self.resize(390, 844)
        self.desktop.values["/font-name"] = "JetBrains Mono 14"
        self.desktop.silent = {"/font-name"}
        self.resize(1440, 900)
        self.desktop.silent = set()
        self.start()
        self.resize(1440, 900)
        self.assertEqual(self.desktop.values, before)
        self.resize(390, 844)
        self.assertEqual(self.desktop.values["/font-name"], "JetBrains Mono 14")

    def test_reset_that_did_not_work_is_repeated(self) -> None:
        self.resize(390, 844)
        self.desktop.values[SETTINGS_WIDTH] = "592"
        self.desktop.resets = False
        self.resize(1440, 900)
        self.assertEqual(json.loads(self.state.read_text())["pending"], "desktop")
        self.desktop.resets = True
        self.start()
        self.resize(1440, 900)
        self.assertNotIn(SETTINGS_WIDTH, self.desktop.values)
        self.assertIsNone(json.loads(self.state.read_text())["pending"])

    def test_window_pushed_under_the_dock_by_a_higher_title_bar_is_fitted_again(self) -> None:
        self.resize(592, 850)
        x, y, width, height = self.desktop.work()
        self.desktop.add("0x1", (x, y, width, height + 20), max=True, old=(40, 60, 500, 500))
        self.watcher.sync()
        self.assert_covers_the_screen("0x1")

    def test_settings_fill_a_phone_although_they_call_themselves_a_dialog(self) -> None:
        self.resize(592, 850)
        settings = {"program": "Xfce4-settings-manager", "type": "DIALOG"}
        self.desktop.add("0x1", (40, 100, 512, 480), **settings)
        self.desktop.add("0x2", (60, 200, 300, 200), parent=True, **settings)
        self.watcher.sync()
        self.assert_covers_the_screen("0x1")
        self.assertFalse(self.desktop.windows["0x2"]["max"])

    def test_settings_opened_on_a_phone_are_not_half_empty_on_a_computer(self) -> None:
        self.resize(592, 850)
        self.desktop.add("0x1", (0, 28, 592, 730), program="xfce4-settings-manager")
        self.watcher.sync()
        self.resize(1440, 900)
        self.assertEqual(self.desktop.windows["0x1"]["area"], (400, 178, 640, 480))

    def test_values_replaced_on_a_narrow_screen_are_those_of_the_image(self) -> None:
        # Otherwise the watcher takes our own look for a choice of the client and never changes it.
        for name, value in layout.IMAGE_VALUES.items():
            setting = layout.SETTINGS[name]
            if setting.store == "gsettings":
                defaults = SOURCE.parents[4] / "etc/dconf/db/local.d/00-desk"
                self.assertIn(f"\n{setting.path}={value}\n", defaults.read_text(encoding="utf-8"))
                continue
            channel = SOURCE.parents[4] / f"defaults/xfce/{setting.store}.xml"
            key = setting.path.rsplit("/", 1)[1]
            with self.subTest(name):
                self.assertIn(f'name="{key}" type="string" value="{value}"', channel.read_text(encoding="utf-8"))

    def test_watcher_hears_about_a_raised_window(self) -> None:
        # A window that leaves the full screen or comes back from the dock changes no list.
        with mock.patch.object(layout.subprocess, "Popen", side_effect=Stopped) as started:
            with self.assertRaises(Stopped):
                self.watcher.watch()
        self.assertIn("_NET_ACTIVE_WINDOW", started.call_args.args[0])

    def test_closed_window_is_not_listened_to_again_and_again(self) -> None:
        tools = self.state.parent / "bin"
        tools.mkdir()
        events, starts = tools / "xprop", tools / "starts"
        events.write_text(f'#!/bin/sh\n[ "$1" = -root ] || {{ echo "$2" >>"{starts}"; exit; }}\necho one\nsleep 1.5\n')
        events.chmod(0o755)
        self.watcher.windows.away = {"0x1"}
        with (
            mock.patch.dict(os.environ, {"PATH": f"{tools}:{os.environ['PATH']}"}),
            mock.patch.object(layout, "SETTLE_SECONDS", 0.05),
            mock.patch.object(self.watcher, "sync") as passes,
        ):
            self.watcher.watch()
        self.assertEqual(starts.read_text(), "0x1\n")
        self.assertEqual(passes.call_count, 2)

    def test_broken_state_file_is_ignored(self) -> None:
        self.state.write_text("{not json")
        self.start()
        self.resize(1440, 900)
        self.assertIs(self.watcher.settings.mode, Mode.DESKTOP)


# One program for every name. The size of the screen and the window live in files.
TOOL = """#!/bin/sh
cd "$FAKE" || exit 1
size=$(cat size); width=${size%x*}; height=${size#*x}
case "$(basename "$0") $*" in
  "xprop -root -spy "*)
    seen=
    while [ -e size ]; do
      now=$(cat size); [ "$now" = "$seen" ] || echo "changed $now"
      seen=$now; sleep 0.05
    done ;;
  "xprop -id 0x1 -spy _NET_WM_STATE")
    seen=none
    while [ -e size ]; do
      now=$(cat state); [ "$now" = "$seen" ] || echo "_NET_WM_STATE(ATOM) = $now"
      seen=$now; sleep 0.05
    done ;;
  *_NET_DESKTOP_GEOMETRY) echo "_NET_DESKTOP_GEOMETRY(CARDINAL) = $width, $height" ;;
  *_NET_WORKAREA) echo "_NET_WORKAREA(CARDINAL) = 0, 28, $width, $((height - 120))" ;;
  *"_NET_WM_STATE") echo "_NET_WM_STATE(ATOM) = $(cat state)" ;;
  *_NET_FRAME_EXTENTS) echo "_NET_FRAME_EXTENTS(CARDINAL) = 0, 0, 0, 0" ;;
  *_NET_WM_WINDOW_TYPE*) echo "_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_NORMAL" ;;
  "wmctrl -l -G") echo "0x1 0 $(cat area) host Claude Code" ;;
  "wmctrl "*" -b add,"*)
    # Like xfwm4: no room for the minimum height, no maximising.
    [ "$((height - 120))" -ge 200 ] || exit 0
    echo "_NET_WM_STATE_MAXIMIZED_VERT, _NET_WM_STATE_MAXIMIZED_HORZ" >state
    echo "0 28 $width $((height - 120))" >area ;;
  "wmctrl "*" -b remove,"*) : >state ;;
  "wmctrl "*" -e "*) echo "${5#0,}" | tr , ' ' >area ;;
  "pgrep "*) exit 1 ;;
esac
"""


class ProgramTest(unittest.TestCase):
    """The program itself, with replaced xprop and wmctrl on the PATH."""

    def setUp(self) -> None:
        """Prepare the programs and one window."""
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        for tool in ("xprop", "wmctrl", "xfconf-query", "gsettings", "pkill", "pgrep", "plank", "desk-unset"):
            (self.folder / tool).write_text(TOOL)
            (self.folder / tool).chmod(0o755)
        (self.folder / "area").write_text("100 100 860 500")

    def start(self, size: str, state: str = "") -> None:
        """Run the watcher until the end of the test."""
        (self.folder / "size").write_text(size)
        (self.folder / "state").write_text(state)
        path = f"{self.folder}:{os.environ['PATH']}"
        environment = {"PATH": path, "HOME": str(self.folder), "FAKE": str(self.folder)}
        code = SOURCE.read_text(encoding="utf-8").replace("LOOK_SECONDS = 5.0", "LOOK_SECONDS = 0.5")
        program = self.folder / "desk_layout.py"
        program.write_text(code, encoding="utf-8")
        watcher = subprocess.Popen([sys.executable, str(program)], env=environment)
        self.addCleanup(watcher.wait, timeout=10)
        self.addCleanup(watcher.terminate)
        self.addCleanup((self.folder / "size").unlink)

    def test_window_leaves_the_strip_when_the_phone_is_turned(self) -> None:
        self.start("904x230")
        self.wait_for_area(self.folder, "0 28 904 110")
        (self.folder / "size").write_text("592x850")
        self.wait_for_area(self.folder, "0 28 592 730")

    def test_window_is_fitted_when_only_its_own_state_changes(self) -> None:
        # F11 or a return from the dock: neither the active window nor the list has to change.
        self.start("592x850", "_NET_WM_STATE_FULLSCREEN")
        # The screen and everything after it has been handled, the watcher only listens now.
        time.sleep(5)
        self.assertEqual((self.folder / "area").read_text(), "100 100 860 500")
        (self.folder / "state").write_text("")
        self.wait_for_area(self.folder, "0 28 592 730")

    def test_window_far_to_the_right_returns_to_its_place(self) -> None:
        """Measured live: 438 became 364, which is 392 - 28.

        xfwm4 keeps as much of a window on the screen as its title bar is high, and it does so before
        anybody hears that the screen has changed.
        """
        self.start("1440x900")
        # Nothing on the screen tells about a window that is dragged, so the watcher has to look.
        time.sleep(4)
        (self.folder / "area").write_text("438 188 700 500")
        time.sleep(1.5)
        (self.folder / "area").write_text("364 188 700 500")
        (self.folder / "size").write_text("392x844")
        self.wait_for_area(self.folder, "0 28 392 724")
        (self.folder / "size").write_text("1440x900")
        self.wait_for_area(self.folder, "438 188 700 500")

    def wait_for_area(self, folder: Path, expected: str) -> None:
        """Wait until the window has this place and size."""
        limit = time.monotonic() + 15
        while (area := (folder / "area").read_text().strip()) != expected and time.monotonic() < limit:
            time.sleep(0.1)
        self.assertEqual(area, expected)


if __name__ == "__main__":
    unittest.main()
