"""Static checks of the image files: syntax and references, no Docker needed."""

import configparser
import re
import stat
import subprocess
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ElementTree
from pathlib import Path

IMAGE = Path(__file__).parent.parent
ROOTFS = IMAGE / "rootfs"


def files(suffix: str, folder: Path = IMAGE) -> list[Path]:
    """Return the files with this suffix."""
    return sorted(folder.rglob(f"*{suffix}"))


def ini(path: Path) -> configparser.RawConfigParser:
    """Parse a .desktop-like file."""
    parser = configparser.RawConfigParser(delimiters=("=",))
    parser.read_string(path.read_text(encoding="utf-8"))
    return parser


class FilesTest(unittest.TestCase):
    """Mistakes that would otherwise show only on a running desktop."""

    def test_xml_is_well_formed(self) -> None:
        found = files(".xml") + files(".svg") + files(".menu")
        self.assertGreater(len(found), 10)
        for path in found:
            with self.subTest(path.name):
                ElementTree.parse(path)

    def test_panel_plugins_are_described(self) -> None:
        root = ElementTree.parse(ROOTFS / "defaults/xfce/xfce4-panel.xml").getroot()
        used = {
            value.get("value")
            for item in root.iter("property")
            if item.get("name") == "plugin-ids"
            for value in item
        }
        described = {
            (item.get("name") or "").removeprefix("plugin-")
            for item in root.iter("property")
            if re.fullmatch(r"plugin-\d+", item.get("name") or "")
        }
        self.assertEqual(used, described)

    def test_our_programs_exist_and_can_run(self) -> None:
        launchers = files(".desktop", ROOTFS)
        self.assertEqual(len(launchers), 4)
        for path in launchers:
            # This one only gives a name to the desktop of the base image.
            if path.name == "xfdesktop.desktop":
                continue
            program = ROOTFS / ini(path)["Desktop Entry"]["Exec"].split()[0].lstrip("/")
            with self.subTest(path.name):
                self.assertTrue(program.stat().st_mode & stat.S_IXUSR, program)

    def test_scripts_are_executable(self) -> None:
        for path in [item for item in IMAGE.rglob("*") if item.is_file()]:
            with path.open("rb") as stream:
                script = stream.read(2) == b"#!"
            if script and path.suffix != ".py":
                with self.subTest(path.name):
                    self.assertTrue(path.stat().st_mode & stat.S_IXUSR)

    def test_dock_order_matches_the_launchers(self) -> None:
        text = (ROOTFS / "etc/dconf/db/local.d/00-desk").read_text(encoding="utf-8")
        order = re.findall(r"'([a-z]+\.dockitem)'", text)
        self.assertEqual(len(order), 4)
        self.assertEqual(sorted(order), [path.name for path in files(".dockitem", ROOTFS)])

    def test_dock_launchers_are_checked_at_build_time(self) -> None:
        # Plank drops an item without a launcher silently, so finish.sh must require each.
        finish = (IMAGE / "build/finish.sh").read_text(encoding="utf-8")
        for path in files(".dockitem", ROOTFS):
            launcher = ini(path)["PlankDockItemPreferences"]["Launcher"]
            with self.subTest(path.name):
                self.assertIn("/" + launcher.rsplit("/", 1)[1] + '"', finish)

    def test_every_version_reaches_the_build(self) -> None:
        versions = (IMAGE / "versions.env").read_text(encoding="utf-8")
        dockerfile = (IMAGE / "Dockerfile").read_text(encoding="utf-8")
        build = (IMAGE / "build.sh").read_text(encoding="utf-8")
        for name in re.findall(r"^([A-Z_]+)=", versions, re.MULTILINE):
            with self.subTest(name):
                self.assertIn(name, build)
                if not name.startswith("BASE_"):
                    self.assertIn(f"ARG {name}\n", dockerfile)

    def test_ports_listen_on_this_machine_only(self) -> None:
        published = re.findall(r"--publish (\S+)", (IMAGE / "run.sh").read_text(encoding="utf-8"))
        self.assertEqual(len(published), 2)
        for value in published:
            self.assertTrue(value.startswith('"127.0.0.1:'), value)

    def test_wallpaper_is_the_same_every_time(self) -> None:
        script = IMAGE / "assets/make_wallpaper.py"
        with tempfile.TemporaryDirectory() as folder:
            pictures = [Path(folder) / "1.svg", Path(folder) / "2.svg"]
            for picture in pictures:
                subprocess.run([sys.executable, str(script), str(picture)], check=True, capture_output=True)
            self.assertEqual(pictures[0].read_bytes(), pictures[1].read_bytes())


if __name__ == "__main__":
    unittest.main()
