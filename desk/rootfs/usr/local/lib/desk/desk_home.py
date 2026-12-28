#!/usr/bin/env python3
"""Prepare the home folder before the desktop starts. Runs as the desktop user, never as root.

An empty home folder is filled once; after that it belongs to the client. A new image brings its look
by itself, except for values copied into the home folder: those change once, and only while they are
still exactly ours.

Every file is opened from folder to folder without following a link. A link, a pipe, a file with a
second name or with another owner is left alone. A changed file is written to a new file beside the
old one and takes its place in one step. A stop at any point leaves whole files, and the next start
finishes the work without doing any of it twice.
"""

import io
import logging
import os
import re
import secrets
import shutil
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import BinaryIO

LOG = logging.getLogger("desk-home")

# The root of the image: this file lies in /usr/local/lib/desk.
IMAGE = Path(__file__).resolve().parents[4]
STATE = ".local/state/desk"
CHANNELS = ".config/xfce4/xfconf/xfce-perchannel-xml"
WORK = "Рабочая папка"
DESKTOP = "Рабочий стол"
WORK_FOLDERS = ("Документы", "Отчёты", "Таблицы", "Картинки", "Задания агенту")
FOLDER = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
# The files changed here are small; a larger one is not what we think it is.
LIMIT = 256 * 1024
ACCESS_LIST = "system.posix_acl_access"

# The colours of the terminal before 2026-12-26. XFCE rewrites the file whenever the layout changes
# the font, so the values are compared and not the file.
OLD_COLOURS = {
    "foreground": b"#eceee9",
    "background": b"#1f2526",
    "palette": b"#2c3435;#f07f6c;#8fcf8a;#f5be1b;#7fb3e6;#cf9be0;#74cbc3;#d5d9d3;"
    b"#7d8987;#ff9c8c;#a9e3a4;#ffd45c;#a0caf5;#e0b7ee;#98e2db;#ffffff",
}
# The colour of the top bar before 2026-12-27: red, green, blue, opacity.
OLD_PANEL = [1.0, 1.0, 1.0, 0.78]
# The parts of its file that matter. No part is searched for beyond the next tag, so the time grows
# with the size of the file and not with its square; a comment without an end takes the rest.
PANEL_PART = re.compile(
    rb'<!--.*?(?:-->|\Z)|<property name="(?P<name>[^"]*)"[^<>]*>|(?P<end></property>)'
    rb'|<value\b[^<>]*\bvalue="(?P<value>[^"]*)"',
    re.DOTALL,
)
TERMINAL_STYLE = b'@import url("/usr/local/lib/desk/terminal.css");'


class Unsuitable(Exception):
    """Something of the client that is not a plain file or folder of his own: it stays as it is."""


class Changed(Exception):
    """Something else has this name since we looked. It stays, and the next start looks again."""


@dataclass(frozen=True)
class Seen:
    """What had a name when we looked: enough to notice another file or other contents."""

    device: int
    inode: int
    mode: int
    size: int
    time: int

    @classmethod
    def of(cls, found: os.stat_result) -> "Seen":
        """Take it from what stat says."""
        return cls(found.st_dev, found.st_ino, found.st_mode, found.st_size, found.st_mtime_ns)


@dataclass(frozen=True)
class Text:
    """A file as it was read.

    Attributes:
        data: What is in it.
        mode: Its rights.
        seen: What it was then.
        access: Its access list, if it has one.
    """

    data: bytes
    mode: int
    seen: Seen
    access: bytes | None = None


def check(found: os.stat_result, name: str, limit: int | None = LIMIT) -> None:
    """Refuse everything but a plain file of this user with one name; None is no limit of the size."""
    if not stat.S_ISREG(found.st_mode):
        raise Unsuitable(f"{name} is not a regular file")
    large = limit is not None and found.st_size > limit
    if found.st_uid != os.geteuid() or found.st_nlink != 1 or large:
        raise Unsuitable(f"{name} has another owner, a second name or an unusual size")


def access_list(file: int) -> bytes | None:
    """Return the access list of an open file."""
    if hasattr(os, "getxattr"):
        # No list, or a disk that knows none.
        with suppress(OSError):
            return os.getxattr(file, ACCESS_LIST)
    return None


def beside(folder: int, name: str, source: BinaryIO, mode: int | None = None, access: bytes | None = None) -> str:
    """Write a new file under a free name into the folder.

    Args:
        folder: The open folder.
        name: The file whose place it will take.
        source: What goes into it.
        mode: Its rights; None means the usual ones.
        access: Its access list.

    Returns:
        The name of the new file.
    """
    temporary = f".{name}.desk-{secrets.token_hex(8)}"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    file = os.open(temporary, flags, 0o666 if mode is None else 0o600, dir_fd=folder)
    try:
        with open(file, "wb") as target:
            shutil.copyfileobj(source, target)
            target.flush()
            if mode is not None:
                os.fchmod(file, mode)
            if access is not None:
                os.setxattr(file, ACCESS_LIST, access)
            os.fsync(file)
    except BaseException:
        discard(folder, temporary)
        raise
    return temporary


def discard(folder: int, temporary: str) -> None:
    """Remove a file that beside() has made."""
    with suppress(OSError):
        os.unlink(temporary, dir_fd=folder)


def look(folder: int, name: str) -> os.stat_result | None:
    """Return what has this name in the folder, be it a link, or None if nothing has."""
    try:
        return os.stat(name, dir_fd=folder, follow_symlinks=False)
    except FileNotFoundError:
        return None


def put(folder: int, temporary: str, name: str, seen: Seen | None) -> None:
    """Give a file that beside() has made its real name.

    Args:
        folder: The open folder.
        temporary: The new file.
        name: Its real name.
        seen: What had this name when we looked; None means nothing.

    Raises:
        Changed: Something else has the name now.
    """
    try:
        # A change between this look and the next call is still lost: there is no call that replaces
        # a file only if it is the one we know. That moment is accepted.
        found = look(folder, name)
        if (Seen.of(found) if found else None) != seen:
            raise Changed(f"{name} has changed since it was read")
        os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        discard(folder, temporary)
        raise


def panel_colour(data: bytes) -> list[re.Match[bytes]]:
    """Return the parts of the colour of the top bar, each as the group "value" of its match."""
    bar, inside = False, False
    parts: list[re.Match[bytes]] = []
    for part in PANEL_PART.finditer(data):
        name = part["name"]
        if inside:
            if part["end"]:
                return parts
            if part["value"] is not None:
                parts.append(part)
        elif name is not None and name.startswith(b"panel-"):
            bar = name == b"panel-1"
        elif bar and name == b"background-rgba":
            inside = not part[0].endswith(b"/>")
    return []


@dataclass
class Home:
    """The home folder of the client.

    Attributes:
        path: The folder itself.
        image: The root of the image.
    """

    path: Path
    image: Path = field(default=IMAGE)

    @contextmanager
    def folder(self, name: str, create: bool = True) -> Iterator[int]:
        """Open a folder without following a link on the way.

        Args:
            name: Its path from the home folder.
            create: Make what is missing.

        Raises:
            FileNotFoundError: There is none and it must not be made.
            Unsuitable: A part of the path is a link or no folder.
        """
        current = os.open(self.path, FOLDER)
        try:
            for part in PurePosixPath(name).parts:
                if part == "..":
                    raise Unsuitable(f"{name} leads out of its folder")
                try:
                    found = os.stat(part, dir_fd=current, follow_symlinks=False)
                except FileNotFoundError:
                    if not create:
                        raise
                    os.mkdir(part, dir_fd=current)
                    found = os.stat(part, dir_fd=current, follow_symlinks=False)
                if not stat.S_ISDIR(found.st_mode):
                    raise Unsuitable(f"{name}: {part} is a link or no folder")
                following = os.open(part, FOLDER | os.O_NOFOLLOW, dir_fd=current)
                os.close(current)
                current = following
            yield current
        finally:
            os.close(current)

    def exists(self, name: str, follow: bool = False) -> bool:
        """Tell whether anything has this name. An error is no answer: it goes to the caller.

        Args:
            name: Its path from the home folder.
            follow: A link that leads nowhere is nothing.
        """
        path = PurePosixPath(name)
        try:
            with self.folder(str(path.parent), create=False) as folder:
                os.stat(path.name, dir_fd=folder, follow_symlinks=follow)
        except FileNotFoundError:
            return False
        return True

    def read(self, name: str) -> Text | None:
        """Return a file, or None if there is none."""
        path = PurePosixPath(name)
        try:
            with self.folder(str(path.parent), create=False) as folder:
                check(os.stat(path.name, dir_fd=folder, follow_symlinks=False), name)
                # A pipe that takes this place now must not stop the start either.
                flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
                with open(os.open(path.name, flags, dir_fd=folder), "rb") as file:
                    found = os.fstat(file.fileno())
                    check(found, name)
                    data, access = file.read(LIMIT), access_list(file.fileno())
                    return Text(data, stat.S_IMODE(found.st_mode), Seen.of(found), access)
        except FileNotFoundError:
            return None

    def write(self, name: str, data: bytes, old: Text | None = None) -> None:
        """Put a complete file in place in one step.

        Args:
            name: Its path from the home folder.
            data: What goes into it.
            old: The file it replaces; its rights stay. None means that there was none.

        Raises:
            Changed: It is not the file that was read any more.
        """
        path = PurePosixPath(name)
        with self.folder(str(path.parent)) as folder:
            rights = (old.mode, old.access) if old else (None, None)
            put(folder, beside(folder, path.name, io.BytesIO(data), *rights), path.name, old.seen if old else None)

    def once(self, mark: str, what: str, change: Callable[[], None]) -> bool:
        """Do a step that must never be done again, whatever the client does later.

        Args:
            mark: Its name in the state folder.
            what: Its name in the log.
            change: The step. If it was stopped half way, it is called once more by the next start.

        Returns:
            True if the step is done, now or earlier.
        """
        try:
            if self.exists(f"{STATE}/{mark}", follow=True):
                return True
            with self.folder(STATE) as state:
                found = look(state, mark)
                # Made before the change: a disk without room for the mark must not let the step through.
                ready = beside(state, mark, io.BytesIO())
                try:
                    self.leave(what, change)
                    put(state, ready, mark, Seen.of(found) if found else None)
                except BaseException:
                    discard(state, ready)
                    raise
        except Exception as error:  # one step must not cost the client the others or the desktop
            LOG.warning("%s: stays as it is: %s", what, error)
            return False
        return True

    def leave(self, what: str, change: Callable[[], None]) -> None:
        """Do a step; what does not suit it is final and no failure."""
        try:
            change()
        except Unsuitable as reason:
            LOG.info("%s: left alone: %s", what, reason)

    def prepend(self, name: str, line: bytes, sign: bytes) -> None:
        """Make the line the first one of a file; what the client has follows as it is.

        Args:
            name: The file.
            line: The line without its end.
            sign: The part of it that shows that it is there already.
        """
        old = self.read(name)
        if old is None or sign not in old.data:
            self.write(name, line + b"\n" + (old.data if old else b""), old)

    def refresh_colours(self) -> None:
        """Replace the old colours of the terminal."""
        name = f"{CHANNELS}/xfce4-terminal.xml"
        old = self.read(name)
        if old is None:
            return
        data, new = old.data, (self.image / "defaults/xfce/xfce4-terminal.xml").read_bytes()
        for colour, ours in OLD_COLOURS.items():
            place = re.compile(rb'name="color-%s" type="string" value="([^"]*)"' % colour.encode())
            found, fresh = list(place.finditer(data)), place.search(new)
            # One colour of the client's own, and the whole set is his choice.
            if [match[1] for match in found] != [ours] or fresh is None:
                return
            data = data[: found[0].start(1)] + fresh[1] + data[found[0].end(1) :]
        LOG.info("terminal: new colours, the old ones were not changed by the client")
        self.write(name, data, old)

    def refresh_panel(self) -> None:
        """Replace the old opacity of the top bar."""
        name = f"{CHANNELS}/xfce4-panel.xml"
        old = self.read(name)
        if old is None:
            return
        parts = panel_colour(old.data)
        fresh = panel_colour((self.image / "defaults/xfce/xfce4-panel.xml").read_bytes())
        try:
            # xfconfd writes 0.78000000000000003 for our 0.78, the same double;
            # 0.781 is another number and the client's own choice.
            if not fresh or [float(part["value"].decode("ascii")) for part in parts] != OLD_PANEL:
                return
        except ValueError:
            return
        LOG.info("top bar: new opacity, the old one was not changed by the client")
        start, end = parts[-1].span("value")
        data = old.data[:start] + fresh[-1]["value"] + old.data[end:]
        self.write(name, data, old)

    def seed(self) -> None:
        """Fill a new home folder."""
        LOG.info("first start: preparing the home folder")
        for folder in WORK_FOLDERS:
            self.leave(folder, lambda name=f"{WORK}/{folder}": self.make(name))
        self.leave("dock", self.copy_dock)
        self.leave("desktop folder", self.localise_desktop)

    def make(self, name: str) -> None:
        """Make a folder with everything above it."""
        with self.folder(name):
            pass

    def copy_dock(self) -> None:
        """Put the launchers of the dock in place, all of them or none."""
        if self.exists(".config/plank"):
            return
        self.make(".config")
        config = self.path / ".config"
        ready = Path(tempfile.mkdtemp(prefix=".plank.desk-", dir=config))
        try:
            shutil.copytree(self.image / "defaults/desk-home/.config/plank", ready, dirs_exist_ok=True)
            os.rename(ready, config / "plank")
        except BaseException:
            shutil.rmtree(ready, ignore_errors=True)
            raise

    def localise_desktop(self) -> None:
        """Give a new machine the Russian folder of the desktop.

        The base image makes "Desktop", and XDG keeps that name once it is there. The old name stays
        as a link to the new folder, because uploads and programs may write there. A Desktop with
        anything in it is left as it is. The link comes last: it says that all this is done.
        """
        if self.exists("Desktop"):
            with self.folder("Desktop", create=False) as folder:
                if os.listdir(folder):
                    raise Unsuitable("Desktop is not empty, it keeps its name")
        name = ".config/user-dirs.dirs"
        dirs = self.read(name)
        self.make(DESKTOP)
        if dirs is None:
            skeleton = self.image / "defaults/desk-home"
            for file in (".config/user-dirs.locale", name):
                if not self.exists(file):
                    self.write(file, (skeleton / file).read_bytes())
            data = (skeleton / name).read_bytes()
        else:
            ours = f'XDG_DESKTOP_DIR="$HOME/{DESKTOP}"'.encode()
            data = re.sub(rb'(?m)^XDG_DESKTOP_DIR="\$HOME/Desktop/*"$', lambda _: ours, dirs.data)
            if data != dirs.data:
                self.write(name, data, dirs)
        # A folder that is named there but missing would send XDG back to the home folder.
        for folder in re.findall(rb'(?m)^XDG_[A-Z]*_DIR="\$HOME/(.*)"$', data):
            self.leave("folder of XDG", lambda path=os.fsdecode(folder): self.make(path))
        with self.folder(".") as home:
            with suppress(FileNotFoundError):
                os.rmdir("Desktop", dir_fd=home)
            os.symlink(DESKTOP, "Desktop", dir_fd=home)

    def files_view(self) -> None:
        """Set what Files shows in the home folder and in its side pane. Nothing is moved or removed."""
        # The image puts the certificate of the stream into "ssl". A list of the client's own stays.
        if not self.exists(".hidden"):
            # Only our link: a real Desktop folder of an earlier machine stays in sight.
            linked = (self.path / "Desktop").is_symlink()
            self.write(".hidden", b"ssl\nDesktop\n" if linked else b"ssl\n")
        if (self.path / WORK).is_dir():
            # Percent-encoded as GTK writes it.
            uri = (self.path / WORK).as_uri().encode()
            self.prepend(".config/gtk-3.0/bookmarks", uri + b" " + WORK.encode(), uri)

    def terminal_air(self) -> None:
        """Add the padding of the terminal. The rules stay in the image; those of the client win."""
        self.prepend(".config/gtk-3.0/gtk.css", TERMINAL_STYLE, TERMINAL_STYLE)

    def install_agent(self) -> None:
        """Put Claude Code where its own updater expects it: as it is, without settings or account."""
        if (self.path / ".local/bin/claude").exists():
            return
        programs = [path for path in sorted((self.image / "opt/desk/claude").glob("*")) if path.is_file()]
        if not programs:
            LOG.error("ERROR: no Claude Code in the image")
            return
        version, versions = programs[0].name, ".local/share/claude/versions"
        LOG.info("installing Claude Code %s", version)
        with self.folder(versions) as folder, programs[0].open("rb") as program:
            found = look(folder, version)
            if found:  # only a copy of an earlier start may be replaced
                check(found, version, limit=None)
            put(folder, beside(folder, version, program, 0o755), version, Seen.of(found) if found else None)
        with self.folder(".local/bin") as folder:
            link = f".claude.desk-{secrets.token_hex(8)}"
            found = look(folder, "claude")
            os.symlink(self.path / versions / version, link, dir_fd=folder)
            put(folder, link, "claude", Seen.of(found) if found else None)


def main(path: Path, image: Path = IMAGE) -> None:
    """Do every step; a failed one is tried again by the next start.

    Args:
        path: The home folder.
        image: The root of the image.
    """
    home = Home(path, image)
    seeded = home.once("seeded", "home folder", home.seed)
    # A mark of its own for every change of a value: who goes back to the old look keeps it.
    home.once("terminal-colours", "colours of the terminal", home.refresh_colours)
    home.once("panel-opacity", "top bar", home.refresh_panel)
    if seeded:  # it looks at the folders and the link made there
        home.once("files-view", "side pane of Files", home.files_view)
    home.once("terminal-air", "padding of the terminal", home.terminal_air)
    try:
        home.install_agent()
    except Exception as error:  # the desktop starts without it
        LOG.error("ERROR: Claude Code is not installed: %s", error)
    LOG.info("done")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="[desk-home] %(message)s")
    main(Path(os.environ["HOME"]))
