"""The look: window buttons, our icons, the wallpaper, an update that keeps the client's choice."""

import base64
import colorsys
import re
import runpy
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

IMAGE = Path(__file__).parent.parent
HOME_SCRIPT = IMAGE / "rootfs/custom-cont-init.d/50-desk-home"
TERMINAL = IMAGE / "rootfs/defaults/xfce/xfce4-terminal.xml"
PANEL = IMAGE / "rootfs/defaults/xfce/xfce4-panel.xml"


def old_look(*paths: Path) -> str:
    """Return the complaints of the function that check.sh uses."""
    done = subprocess.run(
        ["bash", "-c", 'source "$0"; old_look "$@"', str(IMAGE / "check-lib.sh"), *map(str, paths)],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout.strip()


class ColourTest(unittest.TestCase):
    """What goes into the image."""

    def test_no_old_colour_is_left(self) -> None:
        self.assertEqual(old_look(IMAGE / "assets", IMAGE / "rootfs/defaults", IMAGE / "build"), "")

    def test_old_colour_and_missing_file_are_reported(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            icon = Path(name) / "desk.svg"
            icon.write_text('<svg><rect fill="#F5BE1B"/></svg>')
            self.assertIn("desk.svg", old_look(icon))
            self.assertIn("missing", old_look(Path(name) / "nothing.svg"))

    def test_every_page_of_settings_has_its_drawing(self) -> None:
        finish = (IMAGE / "build/finish.sh").read_text(encoding="utf-8")
        named = set(re.findall(r"^  [\w.-]+:([a-z-]+)$", finish, re.MULTILINE))
        drawn = {path.stem.removeprefix("desk-set-") for path in (IMAGE / "assets/icons").glob("desk-set-*")}
        self.assertEqual(named, drawn)


def tile(path: Path) -> str:
    """Return the outline of the rounded square of an icon."""
    found = re.search(r'<clipPath id="c"><path d="([^"]+)"', path.read_text(encoding="utf-8"))
    assert found is not None, path.name
    return found[1]


def hue(colour: str) -> float:
    """Return the hue of #rrggbb in degrees."""
    red, green, blue = (int(colour[start : start + 2], 16) / 255 for start in (1, 3, 5))
    return colorsys.rgb_to_hls(red, green, blue)[0] * 360


class IconTest(unittest.TestCase):
    """Our icons are one family."""

    ICONS = [path for path in sorted((IMAGE / "assets/icons").glob("*.svg")) if path.stem != "desk"]

    def test_every_icon_stands_on_the_same_tile_as_the_icon_of_chrome(self) -> None:
        self.assertGreater(len(self.ICONS), 15)
        self.assertEqual(len({tile(path) for path in self.ICONS}), 1)
        # The Chrome icon of the theme takes 4..60 of 64: another size looks uneven in the dock.
        numbers = [float(item) for item in re.findall(r"[\d.]+", tile(self.ICONS[0]))]
        self.assertEqual((min(numbers), max(numbers)), (4, 60))

    def test_every_page_of_settings_has_its_own_colour(self) -> None:
        tops = {}
        for path in self.ICONS:
            if path.stem.startswith("desk-set-"):
                found = re.search(r'<linearGradient id="t".*?stop-color="(#[0-9a-f]{6})"', path.read_text())
                assert found is not None, path.name
                tops[path.stem] = found[1]
        self.assertEqual(len(set(tops.values())), len(tops))


class ToolTest(unittest.TestCase):
    """The scripts that change the themes at build time."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_tool(self, name: str, *args: str) -> subprocess.CompletedProcess[str]:
        """Run a script of the assets folder on the test folder."""
        return subprocess.run(
            [sys.executable, str(IMAGE / "assets" / name), str(self.folder), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_buttons_keep_the_size_of_the_theme(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 22, 28)
        for name in ("close", "hide", "maximize", "maximize-toggled"):
            (self.folder / f"{name}-active.png").write_bytes(png)
        (self.folder / "close-active.xpm").write_text('static char *a[] = {\n"22 28 2 1",\n')
        (self.folder / "title-1-active.xpm").write_text("stays")
        done = self.run_tool("make_buttons.py")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn('width="22" height="28"', (self.folder / "close-active.svg").read_text())
        left = {path.name for path in self.folder.iterdir() if path.suffix != ".svg"}
        self.assertEqual(left, {"title-1-active.xpm"})

    def test_buttons_are_red_yellow_and_green_with_a_sign(self) -> None:
        draw = runpy.run_path(str(IMAGE / "assets/make_buttons.py"))["draw"]
        for name, low, high in (("close", 340, 360), ("hide", 35, 55), ("maximize", 115, 140)):
            for state in ("active", "prelight", "pressed"):
                with self.subTest(f"{name} {state}"):
                    text = draw(name, state, 24, 28)
                    fill = re.findall(r'<circle r="[\d.]+" fill="(#\w+)"', text)[-1]
                    self.assertTrue(low <= hue(fill) <= high, fill)
                    self.assertRegex(text, r'<path d="M[^"]+" fill="none" stroke="#[0-9a-f]{6}"')
        # A window behind is grey, and «maximise» differs from «make small again».
        self.assertEqual(len({draw(name, "inactive", 24, 28).split("<path")[0] for name in ("close", "hide")}), 1)
        self.assertNotEqual(draw("maximize", "active", 24, 28), draw("maximize-toggled", "active", 24, 28))

    def test_title_bar_and_buttons_of_a_phone_are_large_enough_for_a_finger(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 12, 26)
        for name in ("close", "hide", "maximize", "maximize-toggled", "top-left", "left"):
            (self.folder / f"{name}-active.png").write_bytes(png)
        (self.folder / "title-3-active.xpm").write_text(
            '/* XPM */\nstatic char *t[] = {\n"1 2 2 1",\n"a c #fff s active_color_1",\n"b c #ccc",\n"a",\n"b"};\n'
        )
        # A picture may be a link to another one: it must not be stretched twice.
        (self.folder / "title-2-active.xpm").symlink_to("title-3-active.xpm")
        (self.folder / "themerc").write_text("button_offset=8\nbutton_spacing=6\nshadow_opacity=1\n")
        for tool, *args in (
            ("make_phone_frame.py", "--height", "52"),
            ("make_buttons.py", "--size", "56", "52", "--radius", "15"),
        ):
            done = self.run_tool(tool, *args)
            self.assertEqual(done.returncode, 0, done.stderr)
        for part in (2, 3):
            rows = re.findall('"(.*)"', (self.folder / f"title-{part}-active.xpm").read_text())
            self.assertEqual(rows, ["1 52 2 1", "a c #fff s active_color_1", "b c #ccc", *"a" * 26, *"b" * 26])
        corner = (self.folder / "top-left-active.svg").read_text()
        self.assertIn('width="24" height="52"', corner)
        self.assertIn(base64.b64encode(png).decode(), corner)
        self.assertEqual((self.folder / "left-active.png").read_bytes(), png)
        self.assertIn('width="56" height="52"', (self.folder / "close-active.svg").read_text())
        self.assertEqual((self.folder / "themerc").read_text(), "shadow_opacity=1\nbutton_offset=2\nbutton_spacing=0\n")

    def test_unknown_theme_stops_the_build(self) -> None:
        self.assertNotEqual(self.run_tool("make_phone_frame.py", "--height", "52").returncode, 0)
        self.assertNotEqual(self.run_tool("make_buttons.py").returncode, 0)


class BarTest(unittest.TestCase):
    """The menu of the active program in the top bar."""

    def test_only_the_text_of_the_name_is_bold(self) -> None:
        css = (IMAGE / "assets/gtk-overrides.css").read_text(encoding="utf-8")
        css = re.sub(r"/\*.*?\*/", "", css, flags=re.DOTALL)
        bold = [names for names, rules in re.findall(r"([^{}]+)\{([^}]*)\}", css) if "font-weight: 700" in rules]
        self.assertEqual(len(bold), 1)
        for name in bold[0].split(","):
            # Not the item: the menu under it would take the weight from there.
            place = r"^\.xfce4-panel\.background menubar > menuitem:first-child > (box > )?label$"
            self.assertRegex(name.strip(), place)

    def test_theme_switches_off_the_underlined_letters(self) -> None:
        build = (IMAGE / "build/themes.sh").read_text(encoding="utf-8")
        line = re.search(r"""^printf '[^']*' >>"\$\{theme\}/gtk-3\.0/settings\.ini"$""", build, re.MULTILINE)
        assert line is not None
        # The theme may bring a file of its own, also one without a line break at its end.
        for before in (None, "[Settings]\ngtk-dialogs-use-header=0"):
            with self.subTest(before), tempfile.TemporaryDirectory() as name:
                file = Path(name) / "gtk-3.0/settings.ini"
                file.parent.mkdir()
                if before:
                    file.write_text(before)
                subprocess.run(["bash", "-c", line[0]], env={"theme": name}, check=True)
                self.assertRegex(file.read_text(), r"(?m)^\[Settings\]\ngtk-enable-mnemonics=false$")


class DockTest(unittest.TestCase):
    """The dock of a narrow screen is a plain bar that joins the window above it."""

    def theme(self, name: str) -> dict[str, str]:
        """Return the values of a dock theme."""
        text = (IMAGE / "assets" / name).read_text(encoding="utf-8")
        return dict(line.split("=", 1) for line in text.splitlines() if re.match(r"\w+=", line))

    def test_bar_is_opaque_even_and_square(self) -> None:
        bar = self.theme("dock-bar.theme")
        colours = {value for name, value in bar.items() if re.match("Fill|OuterStroke|InnerStroke", name)}
        # One colour everywhere: a clear outline would let a blue line of the wallpaper through.
        self.assertEqual(len(colours), 1)
        red, green, blue, opacity = map(int, colours.pop().split(";;"))
        self.assertEqual(opacity, 255)
        self.assertLess(max(red, green, blue) - min(red, green, blue), 6)
        self.assertEqual((bar["TopRoundness"], bar["BottomRoundness"]), ("0", "0"))
        self.assertEqual(bar.keys(), self.theme("dock.theme").keys())

    def test_bar_is_installed_under_the_name_the_watcher_uses(self) -> None:
        build = (IMAGE / "build/themes.sh").read_text(encoding="utf-8")
        watcher = (IMAGE / "rootfs/usr/local/lib/desk/desk_layout.py").read_text(encoding="utf-8")
        self.assertIn('"${ASSETS}/dock-bar.theme" "${OUT}/usr/share/plank/themes/Desk-Bar/dock.theme"', build)
        self.assertIn("\"'Desk-Bar'\"", watcher)


class WallpaperTest(unittest.TestCase):
    def picture(self, *args: str) -> str:
        """Draw the wallpaper and return its text."""
        with tempfile.TemporaryDirectory() as name:
            file = Path(name) / "wall.svg"
            script = str(IMAGE / "assets/make_wallpaper.py")
            subprocess.run([sys.executable, script, str(file), *args], check=True)
            return file.read_text(encoding="utf-8")

    def test_the_same_picture_every_time(self) -> None:
        self.assertEqual(self.picture(), self.picture())
        self.assertNotEqual(self.picture(), self.picture("--phone"))

class UpdateTest(unittest.TestCase):
    """A machine with a home folder of the old image starts the new one."""

    OLD = (
        "#2c3435;#f07f6c;#8fcf8a;#f5be1b;#7fb3e6;#cf9be0;#74cbc3;#d5d9d3;"
        "#7d8987;#ff9c8c;#a9e3a4;#ffd45c;#a0caf5;#e0b7ee;#98e2db;#ffffff"
    )

    def updated(self, name: str, text: str) -> str:
        """Start the container twice with this XFCE file in the home folder and return the file."""
        with tempfile.TemporaryDirectory() as folder_name:
            root = Path(folder_name)
            channel = root / "home/.config/xfce4/xfconf/xfce-perchannel-xml"
            for folder in (channel, root / "tools", root / "seed", root / "home/.local/bin"):
                folder.mkdir(parents=True)
            (root / "home/.local/bin/claude").write_text("")
            (root / "tools/s6-setuidgid").write_text('#!/bin/sh\n[ "$1" = abc ] && shift && exec "$@"\n')
            (root / "tools/s6-setuidgid").chmod(0o755)
            file = channel / name
            file.write_text(text)
            script = HOME_SCRIPT.read_text(encoding="utf-8")
            program = "/usr/local/lib/desk/desk_home.py"
            script = script.replace("/usr/bin/python3", sys.executable).replace(program, f"{IMAGE}/rootfs{program}")
            for _ in range(2):
                done = subprocess.run(
                    ["bash", "-c", script],
                    env={"PATH": f"{root}/tools:/usr/bin:/bin:/opt/homebrew/bin", "HOME": str(root / "home")},
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(done.returncode, 0, done.stderr)
            return file.read_text()

    def terminal(self, background: str, palette: str) -> str:
        """Update the settings of a terminal with these colours."""
        return self.updated(
            "xfce4-terminal.xml",
            '<property name="font-name" type="string" value="JetBrains Mono 15"/>\n'
            '<property name="color-foreground" type="string" value="#eceee9"/>\n'
            f'<property name="color-background" type="string" value="{background}"/>\n'
            f'<property name="color-palette" type="string" value="{palette}"/>\n',
        )

    def bar(self, opacity: str, red: str = "1") -> tuple[str, str]:
        """Return the settings of the panel as they were, and after the update."""
        text = PANEL.read_text(encoding="utf-8")
        ours = '<value type="double" value="1"/>\n        ' * 3 + '<value type="double" value="0.55"/>'
        self.assertEqual(text.count(ours), 1)
        before = text.replace(ours, ours.replace('"0.55"', f'"{opacity}"').replace('value="1"', f'value="{red}"', 1))
        return before, self.updated("xfce4-panel.xml", before)

    def test_untouched_colours_become_new_and_the_font_stays(self) -> None:
        text = self.terminal("#1f2526", self.OLD)
        for line in TERMINAL.read_text(encoding="utf-8").splitlines():
            if 'name="color-' in line:
                self.assertIn(line.strip(), text)
        self.assertIn("JetBrains Mono 15", text)

    def test_colours_of_the_client_stay(self) -> None:
        own = self.OLD.replace("#2c3435", "#000000")
        self.assertIn(own, self.terminal("#1f2526", own))
        text = self.terminal("#002b36", self.OLD)
        self.assertIn("#002b36", text)
        self.assertIn(self.OLD, text)

    def test_untouched_opacity_of_the_top_bar_becomes_new(self) -> None:
        # XFCE writes the number with six digits when it saves the file.
        for opacity in ("0.78", "0.780000"):
            with self.subTest(opacity):
                before, after = self.bar(opacity)
                self.assertEqual(after, before.replace(f'"{opacity}"', '"0.55"'))

    def test_top_bar_of_the_client_stays(self) -> None:
        for own in (("0.9", "1"), ("0.78", "0.2")):
            with self.subTest(own):
                before, after = self.bar(*own)
                self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
