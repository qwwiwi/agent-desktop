"""What a person sees in Files and in the top bar: folders, side pane, window title, icons."""

import configparser
import errno
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock
from urllib.parse import unquote

IMAGE = Path(__file__).parent.parent
HOME_SCRIPT = IMAGE / "rootfs/custom-cont-init.d/50-desk-home"
# What 50-desk-home starts as the desktop user.
PROGRAM = "/usr/local/lib/desk/desk_home.py"
FILES = IMAGE / "rootfs/usr/local/bin/desk-files"
SETUP = IMAGE / "rootfs/usr/local/bin/desk-files-setup"
FINISH = IMAGE / "build/finish.sh"
# Thunar's own names: finish.sh stops the build if the program has no such words.
NAMES = ("misc-window-title-style", "hidden-bookmarks", "ThunarLocationButtons", "last-location-bar", "last-separator-position")
STYLE = "THUNAR_WINDOW_TITLE_STYLE_FOLDER_NAME_WITHOUT_THUNAR_SUFFIX"


class Machine(unittest.TestCase):
    """A folder with a home and replacements for programs."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.home = self.root / "home"
        self.tools = self.root / "tools"
        self.home.mkdir()
        self.tools.mkdir()

    def program(self, name: str, text: str) -> None:
        """Write a replacement for a program."""
        path = self.tools / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def run_bash(self, *args: str) -> subprocess.CompletedProcess[str]:
        """Run bash with the replacements first in PATH."""
        return subprocess.run(
            ["bash", *args],
            env={"PATH": f"{self.tools}:{os.environ['PATH']}", "HOME": str(self.home), "FAKE": str(self.root)},
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )


class HomeMachine(Machine):
    """A machine whose container can be started."""

    def setUp(self) -> None:
        super().setUp()
        self.program("s6-setuidgid", '#!/bin/sh\n[ "$1" = abc ] && shift && exec "$@"\n')
        (self.home / ".local/bin").mkdir(parents=True)
        (self.home / ".local/bin/claude").write_text("")

    def start(self) -> str:
        """Start the container and return its log."""
        script = HOME_SCRIPT.read_text(encoding="utf-8")
        script = script.replace("/usr/bin/python3", sys.executable).replace(PROGRAM, f"{IMAGE}/rootfs{PROGRAM}")
        done = self.run_bash("-c", script)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def old_machine(self) -> None:
        """Make the home folder one that an earlier image has filled."""
        state = self.home / ".local/state/desk"
        state.mkdir(parents=True)
        (state / "seeded").write_text("")
        (self.home / "Desktop").mkdir()
        (self.home / "Рабочая папка").mkdir()

    def lines(self, name: str) -> list[str]:
        """Return the lines of a file of the home folder."""
        return (self.home / name).read_text(encoding="utf-8").splitlines()


class HomeTest(HomeMachine):
    """What 50-desk-home leaves in the home folder."""

    def test_new_machine_has_a_russian_desktop_folder(self) -> None:
        # The base image leaves it empty.
        (self.home / "Desktop").mkdir()
        self.start()
        self.assertEqual(os.readlink(self.home / "Desktop"), "Рабочий стол")
        dirs = self.lines(".config/user-dirs.dirs")
        self.assertIn('XDG_DESKTOP_DIR="$HOME/Рабочий стол"', dirs)
        self.assertEqual(self.lines(".config/user-dirs.locale"), ["ru_RU"])
        for line in dirs:
            with self.subTest(line):
                self.assertTrue((self.home / line.split("/", 1)[1].rstrip('"')).is_dir())
        self.assertEqual(self.lines(".hidden"), ["ssl", "Desktop"])

    def test_desktop_with_files_is_neither_moved_nor_hidden(self) -> None:
        (self.home / "Desktop").mkdir()
        (self.home / "Desktop/plan.txt").write_text("own")
        self.assertIn("is not empty", self.start())
        self.assertFalse((self.home / "Desktop").is_symlink())
        self.assertEqual((self.home / "Desktop/plan.txt").read_text(), "own")
        self.assertFalse((self.home / "Рабочий стол").exists())
        self.assertFalse((self.home / ".config/user-dirs.dirs").exists())
        self.assertEqual(self.lines(".hidden"), ["ssl"])

    def test_existing_xdg_list_changes_only_the_desktop(self) -> None:
        (self.home / ".config").mkdir()
        dirs = self.home / ".config/user-dirs.dirs"
        dirs.write_text('XDG_DESKTOP_DIR="$HOME/Desktop"\nXDG_MUSIC_DIR="$HOME/Songs"\n', encoding="utf-8")
        self.start()
        self.assertEqual(
            self.lines(".config/user-dirs.dirs"),
            ['XDG_DESKTOP_DIR="$HOME/Рабочий стол"', 'XDG_MUSIC_DIR="$HOME/Songs"'],
        )
        self.assertTrue((self.home / "Songs").is_dir())

    def test_old_machine_keeps_its_desktop_folder(self) -> None:
        self.old_machine()
        self.start()
        self.assertFalse((self.home / "Desktop").is_symlink())
        self.assertFalse((self.home / "Рабочий стол").exists())
        self.assertEqual(self.lines(".hidden"), ["ssl"])

    def test_work_folder_is_the_first_bookmark(self) -> None:
        self.start()
        (first,) = self.lines(".config/gtk-3.0/bookmarks")
        uri, name = first.split(" ", 1)
        self.assertEqual(name, "Рабочая папка")
        self.assertEqual(unquote(uri), f"file://{self.home}/Рабочая папка")
        self.assertTrue(uri.isascii())

    def test_bookmarks_of_the_client_stay_below_ours(self) -> None:
        self.old_machine()
        marks = self.home / ".config/gtk-3.0/bookmarks"
        marks.parent.mkdir(parents=True)
        # The last line has no newline, as GTK may leave it.
        marks.write_text("file:///srv/one One\nfile:///srv/two", encoding="utf-8")
        self.start()
        self.assertEqual(self.lines(".config/gtk-3.0/bookmarks")[1:], ["file:///srv/one One", "file:///srv/two"])

    def test_bookmarks_survive_a_failed_write(self) -> None:
        self.old_machine()
        marks = self.home / ".config/gtk-3.0/bookmarks"
        marks.parent.mkdir(parents=True)
        marks.write_text("file:///srv/one One\n", encoding="utf-8")
        # No new file can be made beside it.
        marks.parent.chmod(0o500)
        self.addCleanup(marks.parent.chmod, 0o700)
        self.assertIn("side pane of Files: stays as it is", self.start())
        self.assertEqual(marks.read_text(encoding="utf-8"), "file:///srv/one One\n")
        self.assertFalse((self.home / ".local/state/desk/files-view").exists())

    def test_the_view_is_set_only_once(self) -> None:
        self.start()
        # The client removes the bookmark and shows the technical folder.
        (self.home / ".config/gtk-3.0/bookmarks").write_text("")
        (self.home / ".hidden").unlink()
        self.start()
        self.assertEqual(self.lines(".config/gtk-3.0/bookmarks"), [])
        self.assertFalse((self.home / ".hidden").exists())

    def test_hidden_list_of_the_client_stays(self) -> None:
        self.old_machine()
        (self.home / ".hidden").write_text("mine\n")
        self.start()
        self.assertEqual(self.lines(".hidden"), ["mine"])


class TerminalTest(HomeMachine):
    """The air around the text of the terminal."""

    RULES = "usr/local/lib/desk/terminal.css"
    LINE = f'@import url("/{RULES}");'

    def css(self) -> Path:
        """Return the GTK style of the client."""
        return self.home / ".config/gtk-3.0/gtk.css"

    def test_new_home_takes_the_padding_from_the_image(self) -> None:
        # The terminal brings a padding of 1 px that outranks every theme, but not this file.
        self.start()
        self.assertEqual(self.css().read_text(encoding="utf-8").splitlines(), [self.LINE])
        rules = (IMAGE / "rootfs" / self.RULES).read_text(encoding="utf-8")
        self.assertRegex(rules, r"(?m)^vte-terminal \{\n  padding: 12px 14px;\n\}$")
        self.assertNotIn("vte-terminal", (IMAGE / "assets/gtk-overrides.css").read_text(encoding="utf-8"))

    def test_style_of_the_client_follows_ours_and_wins(self) -> None:
        self.old_machine()
        self.css().parent.mkdir(parents=True)
        self.css().write_text("vte-terminal { padding: 2px; }")
        self.start()
        self.assertEqual(self.css().read_text().splitlines(), [self.LINE, "vte-terminal { padding: 2px; }"])

    def test_padding_the_client_removed_does_not_come_back(self) -> None:
        self.start()
        self.css().write_text("")
        self.start()
        self.assertEqual(self.css().read_text(), "")


class SafeUpdateTest(HomeMachine):
    """An update of a home folder that holds more than plain files of XFCE."""

    CHANNELS = ".config/xfce4/xfconf/xfce-perchannel-xml"

    def setUp(self) -> None:
        super().setUp()
        self.old_machine()
        self.gtk = self.home / ".config/gtk-3.0"
        self.gtk.mkdir(parents=True)
        (self.home / self.CHANNELS).mkdir(parents=True)

    def panel(self, opacity: str) -> Path:
        """Write the settings of the top bar with this opacity."""
        text = (IMAGE / "rootfs/defaults/xfce/xfce4-panel.xml").read_text(encoding="utf-8")
        file = self.home / self.CHANNELS / "xfce4-panel.xml"
        file.write_text(text.replace('value="0.55"', f'value="{opacity}"'), encoding="utf-8")
        return file

    def test_root_does_not_open_the_home_folder(self) -> None:
        # Nothing of what is started as the desktop user runs here: what is left is done by root.
        self.program("s6-setuidgid", "#!/bin/sh\nexit 0\n")
        self.panel("0.78")
        shutil.copy(IMAGE / "rootfs/defaults/xfce/xfce4-terminal.xml", self.home / self.CHANNELS)
        for tool in ("sed", "awk", "grep", "cat", "cp", "tee", "mv"):
            self.program(
                tool,
                f'#!/bin/sh\necho "{tool} $*" >>"$FAKE/root"\nexec /usr/bin/env PATH=/usr/bin:/bin {tool} "$@"\n',
            )
        self.start()
        calls = self.root / "root"
        used = [line for line in calls.read_text().splitlines() if str(self.home) in line] if calls.exists() else []
        self.assertEqual(used, [])

    def test_pipe_in_the_place_of_a_file_does_not_stop_the_start(self) -> None:
        pipes = (self.gtk / "bookmarks", self.gtk / "gtk.css", self.home / self.CHANNELS / "xfce4-panel.xml")
        for pipe in pipes:
            os.mkfifo(pipe)
        self.start()
        for pipe in pipes:
            self.assertTrue(pipe.is_fifo())

    def test_failure_of_everything_does_not_stop_the_start(self) -> None:
        self.program("s6-setuidgid", "#!/bin/sh\nexit 1\n")
        self.assertIn("stays as it is", self.start())

    def test_file_with_the_name_of_our_copy_stays(self) -> None:
        for name in ("gtk.css", "bookmarks"):
            (self.gtk / name).write_text("own\n")
            (self.gtk / f"{name}.desk").write_text("precious\n")
        self.start()
        for name in ("gtk.css", "bookmarks"):
            with self.subTest(name):
                self.assertEqual(self.lines(f".config/gtk-3.0/{name}")[1:], ["own"])
                self.assertEqual((self.gtk / f"{name}.desk").read_text(), "precious\n")
        self.assertEqual(len(list(self.gtk.iterdir())), 4)

    def test_linked_files_stay_links_and_their_targets_are_not_changed(self) -> None:
        shared = self.home / "dotfiles"
        shared.mkdir()
        files = (self.gtk / "gtk.css", self.gtk / "bookmarks", self.panel("0.78"))
        for file in files:
            target = shared / file.name
            target.write_text(file.read_text() if file.exists() else "shared\n")
            file.unlink(missing_ok=True)
            file.symlink_to(target)
        before = {file.name: file.read_bytes() for file in shared.iterdir()}
        self.start()
        self.assertEqual({file.name: file.read_bytes() for file in shared.iterdir()}, before)
        for file in files:
            with self.subTest(file.name):
                self.assertTrue(file.is_symlink())

    def test_linked_folder_and_second_name_of_a_file_are_left_alone(self) -> None:
        shared = self.home / "dotfiles"
        self.gtk.rename(shared)
        self.gtk.symlink_to(shared)
        (shared / "gtk.css").write_text("shared\n")
        panel = self.panel("0.78")
        os.link(panel, self.home / "backup.xml")
        before = panel.read_bytes()
        self.start()
        self.assertEqual((shared / "gtk.css").read_text(), "shared\n")
        self.assertEqual([file.name for file in shared.iterdir()], ["gtk.css"])
        self.assertTrue(panel.samefile(self.home / "backup.xml"))
        self.assertEqual(panel.read_bytes(), before)

    def test_rights_of_a_changed_file_stay(self) -> None:
        for name, rights in (("gtk.css", 0o600), ("bookmarks", 0o664)):
            (self.gtk / name).write_text("own\n")
            (self.gtk / name).chmod(rights)
        self.start()
        self.assertEqual(len(self.lines(".config/gtk-3.0/gtk.css")), 2)
        self.assertEqual((self.gtk / "gtk.css").stat().st_mode & 0o7777, 0o600)
        self.assertEqual((self.gtk / "bookmarks").stat().st_mode & 0o7777, 0o664)

    def test_opacity_close_to_the_old_one_is_the_choice_of_the_client(self) -> None:
        for own in ("0.781", "0.7799", "0.784314"):
            with self.subTest(own):
                panel = self.panel(own)
                before = panel.read_bytes()
                self.start()
                self.assertEqual(panel.read_bytes(), before)
                shutil.rmtree(self.home / ".local/state")

    def test_client_who_returns_to_the_old_look_keeps_it(self) -> None:
        panel = self.panel("0.78000000000000003")
        self.start()
        self.assertIn('value="0.55"', panel.read_text())
        before = self.panel("0.780000").read_bytes()
        self.start()
        self.assertEqual(panel.read_bytes(), before)

    def test_large_file_is_left_alone(self) -> None:
        for size, changed in ((256 * 1024, True), (256 * 1024 + 1, False)):
            with self.subTest(size):
                (self.gtk / "gtk.css").write_bytes(b"x" * size)
                self.start()
                self.assertEqual((self.gtk / "gtk.css").stat().st_size > size, changed)
                shutil.rmtree(self.home / ".local/state")

    def test_mark_that_leads_nowhere_is_no_finished_preparation(self) -> None:
        mark = self.home / ".local/state/desk/seeded"
        mark.unlink()
        mark.symlink_to("nothing")
        self.assertIn("first start", self.start())
        self.assertTrue((self.home / ".config/plank").is_dir())
        self.assertNotIn("first start", self.start())

    def test_start_after_a_stop_before_the_mark_adds_nothing(self) -> None:
        self.start()
        for mark in ("terminal-air", "files-view"):
            (self.home / ".local/state/desk" / mark).unlink()
        names = (".config/gtk-3.0/gtk.css", ".config/gtk-3.0/bookmarks")
        before = [self.lines(name) for name in names]
        self.start()
        self.assertEqual([self.lines(name) for name in names], before)


class ModuleTest(unittest.TestCase):
    """The program itself, with an image made of a folder."""

    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location("desk_home", f"{IMAGE}/rootfs{PROGRAM}")
        assert spec is not None and spec.loader is not None
        self.module = importlib.util.module_from_spec(spec)
        sys.modules["desk_home"] = self.module
        spec.loader.exec_module(self.module)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.root = self.folder / "root"
        shutil.copytree(IMAGE / "rootfs/defaults", self.root / "defaults")
        (self.root / "opt/desk/claude").mkdir(parents=True)
        (self.root / "opt/desk/claude/2.0.0").write_text("program")

    def make(self, name: str, old: bool) -> Path:
        """Make a home folder: that of an earlier image or an empty one."""
        home = self.folder / name
        (home / "Desktop").mkdir(parents=True)
        if old:
            channels = home / SafeUpdateTest.CHANNELS
            for folder in (channels, home / ".config/gtk-3.0", home / ".local/state/desk", home / "Рабочая папка"):
                folder.mkdir(parents=True)
            (home / ".local/state/desk/seeded").write_text("")
            (home / ".config/gtk-3.0/gtk.css").write_text("own\n")
            (home / ".config/gtk-3.0/bookmarks").write_text("file:///srv One\n")
            panel = (self.root / "defaults/xfce/xfce4-panel.xml").read_text(encoding="utf-8")
            (channels / "xfce4-panel.xml").write_text(panel.replace('"0.55"', '"0.78"'), encoding="utf-8")
        return home


class StopTest(ModuleTest):
    """The container is stopped, or the disk is full, at every single change of the home folder."""

    class Stopped(BaseException):
        """The container is stopped: no handler for errors catches it."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(self.assertLogs("desk-home"))

    def tree(self, home: Path) -> dict[str, str]:
        """Return everything in the home folder, without copies that a stop has left."""
        found: dict[str, str] = {}
        for path in home.rglob("*"):
            if ".desk-" in str(path):
                continue
            text = "folder"
            if path.is_symlink():
                text = f"-> {os.readlink(path)}"
            elif path.is_file():
                text = path.read_text(encoding="utf-8")
            found[str(path.relative_to(home))] = text.replace(str(home), "HOME")
        return found

    def start_with(self, home: Path, spared: int, error: Callable[[], BaseException], once: bool) -> bool:
        """Start while the calls that change a disk fail after `spared` of them.

        Returns:
            False if there were not so many calls: nothing has failed.
        """
        count = 0

        def wrap(call: Callable[..., object], changes: Callable[..., bool]) -> Callable[..., object]:
            def replacement(*args: object, **more: object) -> object:
                nonlocal count
                if changes(*args):
                    count += 1
                    if count == spared + 1 or (count > spared and not once):
                        raise error()
                return call(*args, **more)

            return replacement

        names = ("replace", "rename", "mkdir", "rmdir", "symlink")
        calls: dict[str, object] = {name: wrap(getattr(os, name), lambda *_: True) for name in names}
        calls["open"] = wrap(os.open, lambda _path, flags=0, *_: bool(flags & os.O_CREAT))
        with mock.patch.multiple(os, **calls):
            try:
                self.module.main(home, self.root)
            except self.Stopped:
                pass
        return count > spared

    def test_next_start_brings_every_home_to_the_same_end(self) -> None:
        def full() -> OSError:
            return OSError(errno.ENOSPC, "No space left on device")

        for old in (True, False):
            whole = self.make(f"whole-{old}", old)
            self.module.main(whole, self.root)
            expected = self.tree(whole)
            self.module.main(whole, self.root)
            self.assertEqual(self.tree(whole), expected)
            for number, (error, once) in enumerate(((self.Stopped, True), (full, True), (full, False))):
                spared, failed = 0, True
                while failed:
                    with self.subTest(old=old, number=number, spared=spared):
                        home = self.make(f"{old}-{number}-{spared}", old)
                        failed = self.start_with(home, spared, error, once)
                        for name, last in (("gtk.css", "own"), ("bookmarks", "file:///srv One")):
                            if old:
                                lines = (home / ".config/gtk-3.0" / name).read_text(encoding="utf-8").splitlines()
                                self.assertEqual(lines[-1], last)
                        self.module.main(home, self.root)
                        self.assertEqual(self.tree(home), expected)
                    spared += 1
                self.assertGreater(spared, 10)

    def test_claude_code_is_installed_as_a_program(self) -> None:
        home = self.make("home", old=False)
        self.module.main(home, self.root)
        program = home / ".local/bin/claude"
        self.assertEqual(os.readlink(program), f"{home}/.local/share/claude/versions/2.0.0")
        self.assertEqual((program.read_text(), program.stat().st_mode & 0o777), ("program", 0o755))


class PersonTest(ModuleTest):
    """What a person has put in the way of the program."""

    def setUp(self) -> None:
        super().setUp()
        self.enterContext(self.assertLogs("desk-home"))

    def test_only_our_own_file_is_replaced_by_the_installer(self) -> None:
        def linked(place: Path) -> None:
            place.with_name("mine").write_text("mine")
            place.symlink_to("mine")

        def second_name(place: Path) -> None:
            place.write_text("mine")
            os.link(place, place.with_name("mine"))

        for number, make in enumerate((os.mkfifo, Path.mkdir, linked, second_name, lambda place: place.symlink_to("no"))):
            with self.subTest(number):
                home = self.make(f"home-{number}", old=False)
                place = home / ".local/share/claude/versions/2.0.0"
                place.parent.mkdir(parents=True)
                make(place)
                before = place.lstat()
                self.module.main(home, self.root)
                after = place.lstat()
                self.assertEqual((after.st_ino, after.st_mode), (before.st_ino, before.st_mode))
                self.assertEqual([path.name for path in place.parent.glob(".*")], [])
                self.assertFalse((home / ".local/bin/claude").is_symlink())
        # A copy of ours, larger than any file of settings, whose link is missing.
        home = self.make("home", old=False)
        place = home / ".local/share/claude/versions/2.0.0"
        place.parent.mkdir(parents=True)
        place.write_bytes(b"x" * (5 * 1024 * 1024))
        self.module.main(home, self.root)
        self.assertEqual((home / ".local/bin/claude").read_text(), "program")

    def test_what_changes_after_the_reading_is_left_alone(self) -> None:
        def text(place: Path) -> None:
            place.write_text("mine\n")

        def replaced(place: Path) -> None:
            data = place.read_bytes() if place.exists() else b""
            place.with_name("new").write_bytes(data)
            place.with_name("new").replace(place)

        def linked(place: Path) -> None:
            place.unlink(missing_ok=True)
            place.symlink_to("mine")

        def pipe(place: Path) -> None:
            place.unlink(missing_ok=True)
            os.mkfifo(place)

        real = self.module.beside
        for old in (True, False):
            for change in (text, replaced, linked, pipe):
                with self.subTest(old=old, change=change.__name__):
                    home = self.make(f"{old}-{change.__name__}", old)
                    place = home / ".config/gtk-3.0/gtk.css"
                    seen: list[os.stat_result] = []

                    def beside(folder: int, name: str, *rest: object) -> str:
                        made = real(folder, name, *rest)
                        if name == "gtk.css" and not seen:
                            change(place)
                            seen.append(place.lstat())
                        return made

                    with mock.patch.object(self.module, "beside", beside):
                        self.module.main(home, self.root)
                    now = place.lstat()
                    self.assertEqual((now.st_ino, now.st_mode, now.st_size), (seen[0].st_ino, seen[0].st_mode, seen[0].st_size))
                    self.assertEqual([path.name for path in place.parent.glob(".*")], [])
                    # Not final: the next start reads the file as it is now.
                    self.assertFalse((home / ".local/state/desk/terminal-air").exists())


class PanelTest(ModuleTest):
    """The search for the colour of the top bar."""

    def values(self, data: bytes) -> list[bytes]:
        """Return the parts of the colour."""
        return [part[part.lastindex] for part in self.module.panel_colour(data)]

    def test_time_grows_with_the_size_only(self) -> None:
        whole = (self.root / "defaults/xfce/xfce4-panel.xml").read_bytes()
        for piece in (
            b'<property name="panel-1" ',
            b'<property name="panel-1"><property name="background-rgba">',
            b'<property name="background-rgba"',
            b"<!--",
            b'<value value="',
        ):
            with self.subTest(piece):
                noise = piece * (256 * 1024 // len(piece))
                start = time.process_time()
                self.values(noise)
                self.values(whole.replace(b"<channel", b"<!--" + noise.replace(b"--", b"") + b"-->\n<channel", 1))
                self.assertLess(time.process_time() - start, 1)

    def test_only_the_colour_of_the_top_bar_is_found(self) -> None:
        whole = (self.root / "defaults/xfce/xfce4-panel.xml").read_bytes()
        ours = [b"1", b"1", b"1", b"0.55"]
        self.assertEqual(self.values(whole), ours)
        comment = b'<!-- <property name="panel-1"><property name="background-rgba"><value value="7"/></property> -->'
        self.assertEqual(self.values(whole.replace(b"<channel", comment + b"<channel", 1)), ours)
        # Without a colour of its own the one of the strip under the dock is not taken for it.
        self.assertEqual(self.values(whole.replace(b'"background-rgba"', b'"other"', 1)), [])


class FilesLaunchTest(Machine):
    """Where Files starts."""

    def opened(self, *args: str) -> list[str]:
        """Return what Thunar was asked to show."""
        self.program("thunar", '#!/usr/bin/env bash\nprintf "%s\\n" "$@"\n')
        done = self.run_bash(str(FILES), *args)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def test_starts_in_the_work_folder(self) -> None:
        (self.home / "Рабочая папка").mkdir()
        self.assertEqual(self.opened(), [f"{self.home}/Рабочая папка"])

    def test_starts_at_home_without_it(self) -> None:
        self.assertEqual(self.opened(), [str(self.home)])

    def test_a_named_folder_is_opened_as_asked(self) -> None:
        (self.home / "Рабочая папка").mkdir()
        self.assertEqual(self.opened("/tmp/a b", "file:///srv"), ["/tmp/a b", "file:///srv"])

    def test_build_points_the_launcher_here_and_checks_the_names_of_the_settings(self) -> None:
        apps = self.root / "applications"
        apps.mkdir()
        launcher = apps / "thunar.desktop"
        launcher.write_text(
            "[Desktop Entry]\nExec=thunar %F\nDBusActivatable=true\nStartupWMClass=Thunar-real\n[Desktop Action x]\nExec=thunar --x\n"
        )
        # sed of macOS wants a suffix after -i.
        self.program("sed", '#!/bin/sh\n[ "$1" = -i ] || exec /usr/bin/sed "$@"\n'
                     '/usr/bin/sed "$2" "$3" >"$3.new" && mv "$3.new" "$3"\n')
        functions = FINISH.read_text(encoding="utf-8").split('\ncase "${1:-}" in')[0]
        functions = functions.replace("/usr/share/applications", str(apps))
        functions = functions.replace("/usr/local/bin/desk-files-setup", str(SETUP))
        known = "\0".join(("", STYLE, *NAMES, ""))
        for program, fine in ((known, True), *((known.replace(name, "other"), False) for name in (STYLE, *NAMES))):
            with self.subTest(fine=fine):
                self.program("thunar-real", program)
                done = self.run_bash("-c", f"{functions}\nfiles_launcher")
                self.assertEqual(done.returncode == 0, fine, done.stdout + done.stderr)
        lines = launcher.read_text().splitlines()
        self.assertEqual(lines[1], "Exec=desk-files %F")
        self.assertEqual(lines[-1], "Exec=thunar --x")
        self.assertNotIn("DBusActivatable=true", lines)
        self.assertIn("\n  files_launcher\n", FINISH.read_text(encoding="utf-8"))


class FilesSetupTest(Machine):
    """Window title and side pane, set inside the session."""

    def setUp(self) -> None:
        super().setUp()
        # xfconf-query -c thunar -p /name [-n ...]: a value is a file named after the property.
        self.program(
            "xfconf-query",
            '#!/usr/bin/env bash\nfile="${FAKE}/${4#/}"\n[[ ! -e "${FAKE}/broken" ]] || exit 1\n'
            'if (($# == 4)); then [[ ! -e "${FAKE}/silent" ]] && cat "${file}"; else shift 4; echo "$*" >"${file}"; fi\n',
        )
        self.program(
            "desk-unset",
            '#!/usr/bin/env bash\n[[ ! -e "${FAKE}/broken" && ! -e "${FAKE}/silent" && ! -e "${FAKE}/${2#/}" ]]\n',
        )

    def setup_files(self) -> subprocess.CompletedProcess[str]:
        """Run the script once."""
        return self.run_bash(str(SETUP))

    def value(self, name: str) -> str:
        """Return how the property was written."""
        return (self.root / name).read_text(encoding="utf-8").strip()

    def test_title_without_the_program_and_no_home_entry(self) -> None:
        self.assertEqual(self.setup_files().returncode, 0)
        self.assertEqual(self.value("misc-window-title-style"), f"-n -t string -s {STYLE}")
        self.assertEqual(self.value("hidden-bookmarks"), f"-n -a -t string -s file://{self.home}")

    def test_path_as_buttons_and_a_side_pane_wide_enough(self) -> None:
        self.assertEqual(self.setup_files().returncode, 0)
        self.assertEqual(self.value("last-location-bar"), "-n -t string -s ThunarLocationButtons")
        self.assertEqual(self.value("last-separator-position"), "-n -t int -s 200")

    def test_home_of_an_earlier_image_gets_only_what_is_new(self) -> None:
        state = self.home / ".local/state/desk"
        state.mkdir(parents=True)
        (state / "files-set").write_text("")
        (self.root / "last-separator-position").write_text("300")
        self.assertEqual(self.setup_files().returncode, 0)
        self.assertEqual(self.value("last-location-bar"), "-n -t string -s ThunarLocationButtons")
        self.assertEqual(self.value("last-separator-position"), "300")
        # The client may have removed these since.
        self.assertFalse((self.root / "misc-window-title-style").exists())
        (self.root / "last-location-bar").unlink()
        self.setup_files()
        self.assertFalse((self.root / "last-location-bar").exists())

    def test_value_of_the_client_stays(self) -> None:
        (self.root / "last-location-bar").write_text("ThunarLocationEntry")
        (self.root / "misc-window-title-style").write_text("own")
        (self.root / "hidden-bookmarks").write_text("own list")
        self.assertEqual(self.setup_files().returncode, 0)
        self.assertEqual((self.value("misc-window-title-style"), self.value("hidden-bookmarks")), ("own", "own list"))
        self.assertEqual(self.value("last-location-bar"), "ThunarLocationEntry")

    def test_set_only_once(self) -> None:
        self.setup_files()
        (self.root / "hidden-bookmarks").unlink()
        self.setup_files()
        self.assertFalse((self.root / "hidden-bookmarks").exists())

    def test_failure_is_tried_again(self) -> None:
        (self.root / "broken").write_text("")
        self.assertNotEqual(self.setup_files().returncode, 0)
        (self.root / "broken").unlink()
        self.assertEqual(self.setup_files().returncode, 0)
        self.assertTrue((self.root / "misc-window-title-style").exists())

    def test_value_that_cannot_be_read_is_not_replaced(self) -> None:
        (self.root / "last-separator-position").write_text("300")
        (self.root / "silent").write_text("")
        self.assertNotEqual(self.setup_files().returncode, 0)
        (self.root / "silent").unlink()
        self.assertEqual(self.setup_files().returncode, 0)
        self.assertEqual(self.value("last-separator-position"), "300")
        self.assertTrue((self.root / "misc-window-title-style").exists())

    def test_session_runs_it(self) -> None:
        session = (IMAGE / "rootfs/usr/local/bin/desk-session").read_text(encoding="utf-8")
        self.assertIn("\n/usr/local/bin/desk-files-setup ||", session)


class BarNameTest(unittest.TestCase):
    """The name of the desktop in the top bar."""

    def test_desktop_is_named_in_russian(self) -> None:
        parser = configparser.RawConfigParser(delimiters=("=",))
        parser.read(IMAGE / "rootfs/usr/share/applications/xfdesktop.desktop", encoding="utf-8")
        entry = parser["Desktop Entry"]
        self.assertEqual(entry["name[ru]"], "Рабочий стол")
        self.assertEqual(entry["startupwmclass"], "Xfdesktop")
        self.assertEqual(entry["nodisplay"], "true")


class FolderIconTest(Machine):
    """Folder icons with a sign of Apple."""

    def theme(self) -> Path:
        """Draw a small theme: two sizes, the symbolic set, an alias and a size without a folder."""
        theme = self.root / "MacTahoe"
        for part in ("places/scalable", "places/16", "places/symbolic", "places/22", "apps/scalable"):
            (theme / part).mkdir(parents=True)
        for size in ("scalable", "16"):
            (theme / f"places/{size}/folder.svg").write_text(f"plain {size}")
            (theme / f"places/{size}/folder-templates.svg").write_text("A")
            (theme / f"places/{size}/user-templates.svg").symlink_to("folder-templates.svg")
        (theme / "places/scalable/folder-applications.svg").write_text("A")
        (theme / "places/scalable/folder-music.svg").write_text("note")
        (theme / "places/symbolic/folder-symbolic.svg").write_text("plain symbolic")
        (theme / "places/symbolic/user-templates-symbolic.svg").write_text("A")
        # No plain folder of this size.
        (theme / "places/22/folder-templates.svg").write_text("A")
        (theme / "apps/scalable/templates.svg").write_text("kept")
        return theme

    def marked(self, *themes: Path) -> list[str]:
        """Return the complaints of the function that check.sh uses."""
        done = self.run_bash("-c", 'source "$0"; marked_folders "$@"', str(IMAGE / "check-lib.sh"), *map(str, themes))
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.splitlines()

    def test_build_puts_the_plain_folder_in_every_size(self) -> None:
        theme = self.theme()
        self.assertEqual(len(self.marked(theme)), 7)
        self.program("gtk-update-icon-cache", '#!/bin/sh\necho "$*" >>"${FAKE}/cache"\n')
        functions = FINISH.read_text(encoding="utf-8").split('\ncase "${1:-}" in')[0]
        done = self.run_bash("-c", f'{functions}\nplain_folders "$1"', "bash", str(theme))
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.marked(theme), [])
        for name, text in {
            "scalable/folder-templates": "plain scalable",
            "scalable/user-templates": "plain scalable",
            "scalable/folder-applications": "plain scalable",
            "16/folder-templates": "plain 16",
            "16/user-templates": "plain 16",
            "symbolic/user-templates-symbolic": "plain symbolic",
            "scalable/folder": "plain scalable",
            "scalable/folder-music": "note",
        }.items():
            with self.subTest(name):
                self.assertEqual((theme / f"places/{name}.svg").read_text(), text)
        self.assertFalse((theme / "places/22/folder-templates.svg").exists())
        self.assertEqual((theme / "apps/scalable/templates.svg").read_text(), "kept")
        self.assertIn(str(theme), (self.root / "cache").read_text())
        self.assertIn("plain_folders /usr/share/icons/MacTahoe ", FINISH.read_text(encoding="utf-8"))

    def test_missing_theme_is_reported(self) -> None:
        self.assertEqual(self.marked(self.root / "nothing"), [f"missing: {self.root}/nothing"])


class CheckTest(Machine):
    """The other helpers of check.sh for Files."""

    def library(self, script: str, *args: str, stdin: str = "") -> str:
        """Run a function of check-lib.sh."""
        done = subprocess.run(
            ["bash", "-c", f'set -euo pipefail; source "$0"; {script}', str(IMAGE / "check-lib.sh"), *args],
            input=stdin,
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    def test_technical_folder_is_reported(self) -> None:
        for name in ("ssl", "extra", "Рабочая папка", "Видео", ".config"):
            (self.home / name).mkdir()
        (self.home / ".config/user-dirs.dirs").write_text('XDG_VIDEOS_DIR="$HOME/Видео"\n', encoding="utf-8")
        self.assertEqual(self.library('unknown_folders "$1"', str(self.home)).split(), ["extra", "ssl"])
        (self.home / ".hidden").write_text("ssl\nextra\n")
        self.assertEqual(self.library('unknown_folders "$1"', str(self.home)), "")

    def test_title_of_a_window(self) -> None:
        windows = (
            "0x01 -1 xfdesktop.Xfdesktop  desk Рабочий стол\n"
            "0x03  0 thunar-real.Thunar-real  desk Рабочая папка\n"
        )
        script = "window_title thunar-real.Thunar-real"
        self.assertEqual(self.library(script, stdin=windows), "Рабочая папка")
        self.assertEqual(self.library(script), "")


if __name__ == "__main__":
    unittest.main()
