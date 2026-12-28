"""The language and the time zone of the desktop: what the client has chosen, at every start."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

IMAGE = Path(__file__).parent.parent
SCRIPT = IMAGE / "rootfs/custom-cont-init.d/40-desk-choices"


class Choices(unittest.TestCase):
    """The start of a container in a folder."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / "config/.config/desk"
        self.services = self.root / "run/s6/container_environment"
        zones = self.root / "usr/share/zoneinfo"
        for path in (self.home, self.services, self.root / "etc", zones / "Etc", self.root / "tools"):
            path.mkdir(parents=True)
        for name in ("Etc/GMT-5", "Etc/GMT+3", "Iran"):
            (zones / name).write_bytes(b"TZif2\0\0")
        (zones / "leapseconds").write_text("# no zone\n")
        # What the container was started with.
        for name, value in (("TZ", "Etc/GMT-3"), ("LC_ALL", "en_US.UTF-8")):
            (self.services / name).write_text(value)
        self.tool("s6-setuidgid", f'echo "$1" >>"{self.root}/readers"\nshift\nexec "$@"')
        if not Path("/usr/bin/timeout").exists():  # macOS has none
            self.tool("timeout", "s=$1; shift; exec perl -e 'alarm shift; exec @ARGV' \"$s\" \"$@\"")

    def tool(self, name: str, text: str) -> None:
        path = self.root / "tools" / name
        path.write_text(f"#!/bin/bash\n{text}\n", encoding="utf-8")
        path.chmod(0o755)

    def start(self) -> str:
        """Start the container and return its log."""
        script = SCRIPT.read_text(encoding="utf-8")
        for place in ("/config/.config", "/run", "/usr/share/zoneinfo", "/etc"):
            script = re.sub(rf"^(readonly \w+=)({place})", rf"\g<1>{self.root}\2", script, flags=re.M)
        done = subprocess.run(
            ["bash", "-c", script],
            env={"PATH": f"{self.root}/tools:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout

    def given(self) -> dict[str, str]:
        """What the desktop and its programs start with."""
        return {path.name: path.read_text() for path in self.services.iterdir()}

    def note(self) -> str:
        return (self.root / "run/desk-language").read_text()

    def test_without_a_choice_the_desktop_speaks_english(self) -> None:
        self.start()
        self.assertEqual(
            self.given(),
            {"LANG": "en_US.UTF-8", "LC_ALL": "en_US.UTF-8", "LANGUAGE": "en_US:en", "TZ": "Etc/GMT-3"},
        )
        self.assertEqual(self.note(), "en\n")
        self.assertEqual(list((self.root / "etc").iterdir()), [])

    def test_choice_counts_from_this_start_and_goes_back(self) -> None:
        (self.home / "language").write_text("ru\n")
        (self.home / "timezone").write_text("Etc/GMT-5\n")
        self.assertIn("language ru, time zone Etc/GMT-5", self.start())
        self.assertEqual(
            self.given(),
            {"LANG": "ru_RU.UTF-8", "LC_ALL": "ru_RU.UTF-8", "LANGUAGE": "ru_RU:ru", "TZ": "Etc/GMT-5"},
        )
        self.assertEqual(self.note(), "ru\n")
        self.assertEqual((self.root / "etc/localtime").readlink(), self.root / "usr/share/zoneinfo/Etc/GMT-5")
        self.assertEqual((self.root / "etc/timezone").read_text(), "Etc/GMT-5\n")
        (self.home / "language").write_text("en\n")
        self.start()
        self.assertEqual((self.given()["LC_ALL"], self.note()), ("en_US.UTF-8", "en\n"))

    def test_only_values_of_the_list_go_further(self) -> None:
        for language in ("de", "ru_RU.UTF-8", "ru\0x", "$(id)", "", "ru" * 100):
            with self.subTest(language=language):
                (self.home / "language").write_text(language)
                self.start()
                self.assertEqual((self.given()["LC_ALL"], self.note()), ("en_US.UTF-8", "en\n"))
        for zone in ("Mars/Base", "../../../etc/passwd", "/etc/passwd", "leapseconds", "Etc", "a b", ""):
            with self.subTest(zone=zone):
                (self.home / "timezone").write_text(zone)
                self.assertIn("time zone of the container", self.start())
                self.assertEqual(self.given()["TZ"], "Etc/GMT-3")
                self.assertFalse((self.root / "etc/localtime").is_symlink())

    def test_pipe_in_the_place_of_a_choice_does_not_stop_the_start(self) -> None:
        os.mkfifo(self.home / "language")
        (self.home / "timezone").mkdir()
        self.start()
        self.assertEqual((self.given()["LC_ALL"], self.given()["TZ"]), ("en_US.UTF-8", "Etc/GMT-3"))

    def test_root_reads_nothing_of_the_client(self) -> None:
        self.start()
        self.assertEqual((self.root / "readers").read_text(), "abc\nabc\n")
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertEqual(text.count("${CHOICES}"), 1)

    def test_image_begins_in_english_and_has_both_languages(self) -> None:
        dockerfile = (IMAGE / "Dockerfile").read_text(encoding="utf-8")
        for line in ("ENV LC_ALL=en_US.UTF-8", "LANG=en_US.UTF-8", "LANGUAGE=en_US:en", "TZ=Etc/GMT-3"):
            self.assertIn(line, dockerfile)
        self.assertIn("language-pack-ru", dockerfile)
        self.assertIn("locale-gen en_US.UTF-8 ru_RU.UTF-8", (IMAGE / "build/finish.sh").read_text(encoding="utf-8"))
        # Nothing renames the folders of the client when the language changes.
        self.assertIn("\nenabled=False\n", (IMAGE / "rootfs/etc/xdg/user-dirs.conf").read_text(encoding="utf-8"))
        self.assertTrue(os.access(SCRIPT, os.X_OK))


if __name__ == "__main__":
    unittest.main()
