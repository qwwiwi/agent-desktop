"""Every security check of check.sh must be able to fail: bad input goes in, a complaint comes out."""

import os
import struct
import subprocess
import tempfile
import textwrap
import threading
import unittest
import zlib
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

IMAGE = Path(__file__).parent.parent
LIBRARY = IMAGE / "check-lib.sh"


def call(
    script: str, *args: str, stdin: str = "", tools: Path | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a line of shell with the functions of check-lib.sh.

    Args:
        script: The line; its arguments are $1, $2 and so on.
        *args: The arguments.
        stdin: Text for the standard input.
        tools: Folder with replacements for programs.

    Returns:
        The finished process.
    """
    environment = dict(os.environ)
    if tools is not None:
        environment["PATH"] = f"{tools}:{environment['PATH']}"
    return subprocess.run(
        ["bash", "-c", f'set -euo pipefail; source "$0"; {script}', str(LIBRARY), *args],
        input=stdin,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )


class PortsTest(unittest.TestCase):
    """Published ports, as `docker port` prints them."""

    def complaints(self, ports: str, network: str = "bridge") -> str:
        """Return what the check says; an empty text means closed."""
        done = call('open_ports "$1"', network, stdin=ports)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_this_machine_only_is_closed(self) -> None:
        ports = "3000/tcp -> 127.0.0.1:3200\n3001/tcp -> 127.0.0.1:3201\n"
        self.assertEqual(self.complaints(ports), "")

    def test_open_addresses_are_reported(self) -> None:
        for address in ("0.0.0.0:3200", "[::]:3200", ":3200", "203.0.113.5:3200", "127.0.0.10:3200"):
            with self.subTest(address):
                ports = f"3001/tcp -> 127.0.0.1:3201\n3000/tcp -> {address}\n"
                self.assertIn(address, self.complaints(ports))

    def test_no_published_port_is_reported(self) -> None:
        self.assertIn("no published port", self.complaints(""))

    def test_host_network_is_reported(self) -> None:
        closed = "3000/tcp -> 127.0.0.1:3200\n"
        self.assertIn("network", self.complaints(closed, "host"))
        self.assertIn("network", self.complaints(closed, ""))


class Stream(BaseHTTPRequestHandler):
    """Answers like Selkies: 101 to the allowed origin and holds the line, 403 to the others."""

    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        """Answer the upgrade request."""
        allowed = self.path == "/api/websockets" and self.headers["Origin"] == "https://our.domain"
        if not allowed or self.headers["Upgrade"] != "websocket":
            self.send_error(403)
            return
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.end_headers()
        self.wfile.flush()
        self.rfile.read(1)

    def log_message(self, format: str, *args: object) -> None:
        """Stay silent."""


@unittest.skipIf(os.getenv("NO_SOCKETS"), "needs loopback")
class OriginTest(unittest.TestCase):
    """The answer of the stream to a page of another site."""

    def test_status_of_the_stream(self) -> None:
        server = HTTPServer(("127.0.0.1", 0), Stream)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        url = f"http://127.0.0.1:{server.server_port}/api/websockets"
        for origin, status in (("https://our.domain", "101"), ("https://evil.example", "403"), ("null", "403")):
            with self.subTest(origin):
                done = call('STREAM_WAIT=1 stream_status "$1" "$2" env', url, origin)
                self.assertEqual((done.returncode, done.stdout), (0, status), done.stderr)

    def test_dead_stream_is_not_a_refusal(self) -> None:
        done = call('STREAM_WAIT=1 stream_status "$1" "$2" env', "http://127.0.0.1:1/", "null")
        self.assertEqual((done.returncode, done.stdout), (0, "000"))


class WindowTest(unittest.TestCase):
    """The list of windows, as `wmctrl -l -x` prints it."""

    WINDOWS = (
        "0x01 -1 xfdesktop.Xfdesktop  desk Стол\n"
        "0x02  0 desk-claude.Desk-claude  desk mousepad notes\n"
        "0x03  0 thunar-real.Thunar-real  desk Файлы\n"
    )

    def test_only_the_class_counts(self) -> None:
        self.assertEqual(call('has_window "$1"', "thunar", stdin=self.WINDOWS).returncode, 0)
        # The word stands in the title of another window.
        self.assertEqual(call('has_window "$1"', "mousepad", stdin=self.WINDOWS).returncode, 1)
        self.assertEqual(call('has_window "$1"', "thunar").returncode, 1)


class BoundsTest(unittest.TestCase):
    """The real place of a window, as `xwininfo` and `xprop` print it."""

    def bounds(self, x: int, y: int, width: int, height: int, frame: str) -> str:
        """Return the bounds that the check finds."""
        text = (
            'xwininfo: Window id: 0x1 "Width: 5"\n'
            f"  Absolute upper-left X:  {x}\n  Absolute upper-left Y:  {y}\n"
            f"  Relative upper-left X:  1\n  Relative upper-left Y:  52\n  Width: {width}\n  Height: {height}\n{frame}\n"
        )
        return call("frame_bounds", stdin=text).stdout.strip()

    def test_frame_belongs_to_the_window(self) -> None:
        self.assertEqual(self.bounds(1, 80, 590, 677, "_NET_FRAME_EXTENTS(CARDINAL) = 1, 1, 52, 1"), "0 28 592 730")
        self.assertEqual(self.bounds(0, 28, 592, 730, "_NET_FRAME_EXTENTS:  not found."), "0 28 592 730")
        self.assertEqual(call("frame_bounds", stdin="xwininfo: error").stdout, "")

    def test_maximised_window_with_the_size_of_the_strip_is_reported(self) -> None:
        # The functions of check.sh itself, on a desktop with one window.
        source = (LIBRARY.parent / "check.sh").read_text(encoding="utf-8")
        functions = source[source.index("# bounds WINDOW:") : source.index("in_mode() {")]
        desk = """desk() {
          case "$*" in
            "xprop -root _NET_WORKAREA") echo "_NET_WORKAREA(CARDINAL) = 0, 28, 592, 730, 0, 28, 592, 730" ;;
            "wmctrl -l") echo "0x1  0 desk Claude Code" ;;
            "xwininfo "*) printf '%s\\n' "Absolute upper-left X: 1" "Absolute upper-left Y: 80" "Width: $W" "Height: $H" ;;
            *_NET_FRAME_EXTENTS) echo "_NET_FRAME_EXTENTS(CARDINAL) = 1, 1, 52, 1" ;;
            *) echo "_NET_WM_WINDOW_TYPE(ATOM) = _NET_WM_WINDOW_TYPE_NORMAL"
               echo "_NET_WM_STATE(ATOM) = _NET_WM_STATE_MAXIMIZED_VERT, _NET_WM_STATE_MAXIMIZED_HORZ" ;;
          esac
        }"""
        for size, complaint in (("W=590 H=677", ""), ("W=902 H=57", "«0 28 904 110» in «0 28 592 730»")):
            with self.subTest(size):
                done = call(f"{size}\n{desk}\n{functions}\nunfilled")
                self.assertEqual((done.returncode, done.stdout.strip()), (0, complaint), done.stderr)

    def test_only_a_window_that_fills_the_free_area_passes(self) -> None:
        area = "0 28 592 730"
        for bounds, fits in (
            ("0 28 592 730", True),
            ("0 28 588 712", True),  # a terminal stops at a whole line
            ("0 28 904 110", False),  # maximised for the strip above the keyboard
            ("0 28 592 760", False),  # under the dock
            ("0 90 592 730", False),
            ("", False),
        ):
            with self.subTest(bounds):
                done = call('misfit "$1" "$2"', area, bounds)
                self.assertEqual((done.returncode, done.stdout == ""), (0, fits), done.stderr)


class PagesTest(unittest.TestCase):
    """The pages that Settings shows."""

    def test_only_a_visible_technical_page_is_reported(self) -> None:
        pages = {
            "xfce-mouse-settings": "Categories=X-XFCE-SettingsDialog;",
            "xfce-wm-settings": "NoDisplay=true\nCategories=X-XFCE-SettingsDialog;",
            "xfce4-color-settings": "Categories=X-XFCE-SettingsDialog;",
            "thunar": "Categories=System;",
        }
        with tempfile.TemporaryDirectory() as name:
            for page, text in pages.items():
                (Path(name) / f"{page}.desktop").write_text(f"[Desktop Entry]\n{text}\n")
            done = call('extra_pages "$1"', name)
        self.assertEqual((done.returncode, done.stdout), (0, "xfce4-color-settings\n"), done.stderr)


class ClientFilesTest(unittest.TestCase):
    """The comparison of a home folder before and after an update."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        for name, text in {
            "Рабочая папка/a b.txt": "one\n",
            ".config/gtk-3.0/gtk.css": "own\n",
            ".config/gtk-3.0/bookmarks": "file:///srv One\n",
            ".cache/noise": "",
            "ssl/cert.pem": "",
        }.items():
            (self.home / name).parent.mkdir(parents=True, exist_ok=True)
            (self.home / name).write_text(text, encoding="utf-8")
        (self.home / "link").symlink_to("Рабочая папка")

    def files(self, whole: str = "") -> str:
        """Return the list."""
        done = call('person_files "$1" "$2"', str(self.home), whole)
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        return done.stdout

    def test_lines_of_an_update_are_no_change(self) -> None:
        before, whole = self.files(), self.files("whole")
        self.assertEqual(len(before.splitlines()), 4)
        gtk = self.home / ".config/gtk-3.0"
        (gtk / "gtk.css").write_text('@import url("/usr/local/lib/desk/terminal.css");\nown\n')
        (gtk / "bookmarks").write_text("file:///config/%D0%A0 Рабочая папка\nfile:///srv One\n", encoding="utf-8")
        self.assertEqual(self.files(), before)
        self.assertNotEqual(self.files("whole"), whole)

    def test_every_change_of_the_client_files_is_seen(self) -> None:
        gtk, text = self.home / ".config/gtk-3.0", self.home / "Рабочая папка/a b.txt"
        for change in (
            lambda: (gtk / "gtk.css").write_text("other\n"),
            lambda: (gtk / "gtk.css").chmod(0o600),
            lambda: (gtk / "bookmarks").unlink(),
            lambda: (gtk / ".gtk.css.desk-1").write_text(""),
            lambda: text.write_text("two\n"),
            lambda: (self.home / "link").unlink(),
        ):
            before = self.files()
            change()
            self.assertNotEqual(self.files(), before)

    def test_pipe_does_not_stop_the_list(self) -> None:
        os.mkfifo(self.home / ".config/gtk-3.0/pipe")
        for whole in ("", "whole"):
            done = subprocess.run(
                ["bash", "-c", 'source "$0"; person_files "$1" "$2"', str(LIBRARY), str(self.home), whole],
                capture_output=True,
                text=True,
                timeout=10,
                check=True,
            )
            self.assertIn(".config/gtk-3.0/pipe p", done.stdout)

    def test_lost_setting_is_reported_and_a_new_one_is_not(self) -> None:
        def lost(before: str, after: str) -> str:
            return call('lost_lines "$1" "$2"', before, after).stdout.strip()

        self.assertEqual(lost("/a 1\n/b 2", "/b 2\n/new 3\n/a 1"), "")
        self.assertEqual(lost("/a 1\n/b 2", "/a 10\n/b 2"), "/a 1")
        self.assertEqual(lost("/a 1", ""), "/a 1")
        self.assertEqual(lost("", "/a 1"), "nothing was noted before")


class UpdateFlowTest(unittest.TestCase):
    """The part of check.sh about an update, on a folder instead of two containers."""

    # The programs of the desktop: every value is a line of a file.
    DESK = r"""
        cd "$1"; PATH="$1/tools:${PATH}"; STATE="$1/config/state"; previous=old; image=sha256:new; name=desk; out=.; DOCK=dock; export HOME="$PWD/config"
        ok() { :; }; bad() { echo "FAIL $*"; }; title() { :; }; shot() { :; }; sleep() { :; }; mode() { echo desktop; }
        expect() { [[ "$2" == "$3" ]] || bad "$1: «$2», «$3»"; }
        wait_for() { shift; "$@"; }
        desk_ready() { [[ -e running ]]; }
        in_mode() { :; }; open_settings() { :; }; close_settings() { :; }
        as_user() { "$@"; }
        setting() { desk xfconf-query -c "$1" -p "$2"; }
        put() { grep -v "^$1 " store >store.new || true; echo "$1 $2" >>store.new; mv store.new store; }
        get() { sed -n "s|^$1 ||p" store; }
        desk() {
          case "$*" in
            env*-s*) put opacity "${!#}0000" ;;
            env*) echo "Value is an array with 4 items:"; get opacity ;;
            bash*) "$@" ;;
            # Like the real one: names in a column, and no contents of an array.
            xfconf-query*-lv) grep "^$3 " store | sed "s|^$3 ||; s| |      |; s|\t.*|<<UNSUPPORTED>>|" || true ;;
            xfconf-query*" -s "*) put "$3 $5" "${!#}" ;;
            xfconf-query*) get "$3 $5" ;;
            "gsettings set"*) put "plank $4" "$5" ;;
            "dconf dump"*) echo "[docks/dock1]"; sed -n "s|^plank icon-size |icon-size=|p" store ;;
          esac
        }
        docker() {
          echo "docker $*" >>calls
          case "$*" in
            "image inspect"*) echo sha256:old ;;
            "container inspect"*) [[ -e "${TAKEN}" ]] ;;
            "volume inspect"*) [[ -e "${TAKEN}-home" ]] ;;
            "stop "*) rm running ;;
            "restart "*) DESK_IMAGE=sha256:new ./run.sh ;;
          esac
        }
    """
    RUN = r"""#!/usr/bin/env bash
        set -euo pipefail
        touch running
        home=config/.config/gtk-3.0
        if [[ "${BAD}" == raced ]]; then echo "the name is taken" >&2; exit 1; fi
        if [[ "${DESK_IMAGE}" == old ]]; then
          mkdir -p "config/Рабочая папка" config/state
          printf 'thunar /own a  b\nthunar /list one\ttwo\n' >store
          # An image that knows the steps already has done them in its own home folder.
          if [[ "${BAD}" == known ]]; then touch done config/state/{terminal-air,files-view,panel-opacity}; fi
          exit
        fi
        if [[ ! -e done || "${BAD}" == twice ]]; then
          for line in 'gtk.css @import url("/usr/local/lib/desk/terminal.css");' "bookmarks file:///config/x Рабочая папка"; do
            { echo "${line#* }"; cat "${home}/${line%% *}"; } >copy
            cat copy >"${home}/${line%% *}"
          done
          sed 's/^opacity .*/opacity 0.550000/' store >copy; cat copy >store
          touch done
        fi
        case "${BAD}" in
          file) echo lost >"${home}/bookmarks.desk" ;;
          rights) chmod 644 "${home}/gtk.css" ;;
          setting) sed '/window-width/d' store >copy; cat copy >store ;;
          spaces) sed 's/a  b/a b/' store >copy; cat copy >store ;;
          array) sed 's/two/three/' store >copy; cat copy >store ;;
        esac
    """

    # xfconf-query -c CHANNEL -l, and -p NAME with an array as the real one prints it.
    QUERY = r"""#!/usr/bin/env bash
        if [[ "$3" == -l ]]; then sed -n "s|^$2 \([^ ]*\) .*|\1|p" store; exit; fi
        value="$(sed -n "s|^$2 $4 ||p" store)"
        [[ "${value}" != *$'\t'* ]] || printf 'Value is an array with 2 items:\n\n'
        tr '\t' '\n' <<<"${value}"
    """

    def run_update(self, bad: str, taken: str = "") -> tuple[subprocess.CompletedProcess[str], str]:
        """Run that part of the check.

        Args:
            bad: What the update does wrong.
            taken: "desk-update" for a container that is there already, "volume" for its volume.

        Returns:
            The finished process and the calls of docker.
        """
        source = (LIBRARY.parent / "check.sh").read_text(encoding="utf-8")
        part = source[source.index("refuse_taken() {") : source.index('if [[ -n "${previous}" ]]; then\n  # Said now')]
        part += source[source.index("client_files() {") : source.index("if ((restart)); then\n  title")]
        part += source[source.index('if [[ -n "${previous}" ]]; then\n  title') : source.index("printf '\\n%s passed")]
        part = part.replace('"$(dirname "${BASH_SOURCE[0]}")/run.sh"', "./run.sh")
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name).resolve()
            (folder / "run.sh").write_text(textwrap.dedent(self.RUN), encoding="utf-8")
            (folder / "run.sh").chmod(0o755)
            (folder / "tools").mkdir()
            (folder / "tools/xfconf-query").write_text(textwrap.dedent(self.QUERY), encoding="utf-8")
            (folder / "tools/xfconf-query").chmod(0o755)
            for name, there in (("taken", "container"), ("taken-home", "volume")):
                if taken == there:
                    (folder / name).touch()
            code = self.DESK + part.replace("/config", f"{folder}/config")
            done = call(f"export BAD=\"$2\" TAKEN=taken\n{code}", str(folder), bad)
            return done, (folder / "calls").read_text()

    def failures(self, bad: str) -> list[str]:
        """Return the failures the check reports for an update that does this harm."""
        done, calls = self.run_update(bad)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(calls.endswith("docker rm -f desk-update\ndocker volume rm desk-update-home\n"), calls)
        return [line for line in done.stdout.splitlines() if line.startswith("FAIL")]

    def test_desktop_of_another_run_is_not_removed(self) -> None:
        for bad, taken in (("", "container"), ("", "volume"), ("raced", "")):
            with self.subTest(bad=bad, taken=taken):
                done, calls = self.run_update(bad, taken)
                self.assertNotEqual(done.returncode, 0)
                self.assertNotRegex(calls, "docker (rm|volume rm|stop)")
                self.assertIn("desk-update", done.stderr)

    def test_update_from_an_image_that_has_done_the_steps(self) -> None:
        self.assertEqual(self.failures("known"), [])

    def test_careful_update_passes_and_a_harmful_one_does_not(self) -> None:
        self.assertEqual(self.failures(""), [])
        for bad, complaint in (
            ("file", "files of the client changed by the update"),
            ("rights", "files of the client changed by the update"),
            ("setting", "settings of the client lost by the update"),
            ("spaces", "settings of the client lost by the update"),
            ("array", "settings of the client lost by the update"),
            ("twice", "files changed by the second start"),
            ("twice", "opacity the client has chosen"),
        ):
            with self.subTest(bad):
                self.assertIn(complaint, "\n".join(self.failures(bad)))


class RestartFlowTest(unittest.TestCase):
    """The part of check.sh about a restart, on a folder instead of a container."""

    def test_file_of_the_person_with_the_name_of_our_note_stays(self) -> None:
        source = (LIBRARY.parent / "check.sh").read_text(encoding="utf-8")
        part = source[source.index("client_files() {") : source.index('if [[ -n "${previous}" ]]; then\n  title')]
        with tempfile.TemporaryDirectory() as name:
            home = Path(name).resolve() / "config"
            (home / "Рабочая папка").mkdir(parents=True)
            own = home / "Рабочая папка/check.txt"
            own.write_text("precious")
            done = call(
                """restart=1; name=desk; DOCK=dock; out=.
                ok() { :; }; bad() { echo "FAIL $*"; }; title() { :; }; shot() { :; }; sleep() { :; }; docker() { :; }
                desk() { :; }; setting() { echo "JetBrains Mono 13"; }; claude_windows() { echo 1; }; wait_for() { :; }
                expect() { [[ "$2" == "$3" || "$1" =~ ^(dock size|difference|desktop folder) ]] || bad "$1: «$2», «$3»"; }
                as_user() { "$@"; }; speaks() { cat "${CHOICES}/language" >>"${CHOICES}/seen"; }
                CHOICES=/config/.config/desk
                """.replace("/config", str(home))
                + part.replace("/config", str(home)),
            )
            self.assertEqual((done.returncode, done.stdout), (0, ""), done.stderr)
            # The other language is looked at after the restart, and nothing of the choice is left.
            left = home / ".config/desk"
            self.assertEqual([path.name for path in left.iterdir()], ["seen"])
            self.assertEqual((left / "seen").read_text(), "ru\n")
            self.assertEqual([path.name for path in own.parent.iterdir()], ["check.txt"])
            self.assertEqual(own.read_text(), "precious")


class DesktopNameTest(unittest.TestCase):
    """The name of the desktop in the top bar."""

    def test_missing_name_is_a_failure(self) -> None:
        source = (LIBRARY.parent / "check.sh").read_text(encoding="utf-8")
        part = source[source.index("desktop_named() {") : source.index("desk wmctrl -k off")]
        for name, result in (("Desktop", "ok"), ("", "FAIL"), ("Xfdesktop", "FAIL")):
            with self.subTest(name):
                done = call(
                    """desk() { :; }; shot() { :; }; sleep() { :; }; out=.
                    wait_for() { shift; "$@"; }
                    desktop_name() { echo "${NAME}"; }
                    expect() { [[ "$1" != "name of the desktop" ]] || { [[ "$2" == "$3" ]] && echo ok || echo FAIL; }; }
                    NAME="$1"; """
                    + part,
                    name,
                )
                self.assertEqual((done.returncode, done.stdout.strip()), (0, result), done.stderr)


class PersonalTest(unittest.TestCase):
    """The search for accounts and keys, on a folder instead of the image."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        for name in ("config/.config", "proc", "usr/local"):
            (self.root / name).mkdir(parents=True)

    def found(self) -> list[str]:
        """Return the paths found, from the root of the image."""
        done = call('sh -c "${PERSONAL_SEARCH}" sh "$1"', str(self.root))
        self.assertEqual(done.returncode, 0, done.stderr)
        return [line.removeprefix(str(self.root)) for line in done.stdout.splitlines()]

    def test_clean_image(self) -> None:
        (self.root / "config/notes.txt").write_text("nothing here")
        (self.root / "proc/.env").write_text("")
        self.assertEqual(self.found(), [])

    def test_accounts_and_keys_are_found(self) -> None:
        (self.root / "config/.claude.json").write_text("{}")
        (self.root / "config/.config/Login Data").write_text("")
        for number, kind in enumerate(("", "RSA ", "ENCRYPTED ")):
            (self.root / f"usr/local/{number}").write_text(f"-----BEGIN {kind}PRIVATE KEY-----\n")
        self.assertEqual(
            sorted(self.found()),
            ["/config/.claude.json", "/config/.config/Login Data", "/usr/local/0", "/usr/local/1", "/usr/local/2"],
        )

    def test_volumes_are_not_skipped(self) -> None:
        # /config is a volume of the base image: -xdev would step over it.
        done = call('printf %s "${PERSONAL_SEARCH}"')
        self.assertIn("find", done.stdout)
        self.assertNotIn("-xdev", done.stdout)


class ScreenshotTest(unittest.TestCase):
    """An old picture must not pass for a new one."""

    # A container made of a folder: exec runs the command on this machine, cp copies.
    DOCKER = """#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  cp) cp "${2#*:}" "$3" ;;
  exec)
    while [[ "$1" != rm && "$1" != scrot ]]; do shift; done
    if [[ "$1" == rm ]]; then "$@"; exit; fi
    [[ "${SCROT:-}" == works ]] && echo new >"${!#}"
    ;;
esac
"""

    def test_failed_screenshot(self) -> None:
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            (folder / "docker").write_text(self.DOCKER)
            (folder / "docker").chmod(0o755)
            inside, outside = folder / "inside.png", folder / "outside.png"
            for scrot, expected in (("broken", 1), ("works", 0)):
                with self.subTest(scrot):
                    inside.write_text("old")
                    outside.write_text("old")
                    line = 'export SCROT="$1"; SHOT_FILE="$2" take_shot desk "$3"'
                    done = call(line, scrot, str(inside), str(outside), tools=folder)
                    self.assertEqual(done.returncode, expected, done.stderr)
                    self.assertEqual(outside.exists(), expected == 0)
            self.assertEqual(outside.read_text(), "new\n")


class BarTest(unittest.TestCase):
    """What check-bar.py sees in the top bar."""

    def picture(self, *marks: int) -> bytes:
        """Draw a bar with a letter of 8 x 12 px at each of these places."""
        rows = bytearray()
        for y in range(40):
            dark = [8 <= y < 20 and any(mark <= x < mark + 8 for mark in marks) for x in range(200)]
            rows += b"\0" + b"".join(b"\x0a\x0a\x0a" if ink else b"\xe8\xf1\xfb" for ink in dark)
        header = struct.pack(">IIBBBBB", 200, 40, 8, 2, 0, 0, 0)
        parts = ((b"IHDR", header), (b"IDAT", zlib.compress(bytes(rows))), (b"IEND", b""))
        return b"\x89PNG\r\n\x1a\n" + b"".join(
            struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))
            for name, data in parts
        )

    def seen(self, empty: bytes, window: bytes) -> str:
        """Run the program."""
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / "empty.png", Path(folder) / "window.png"]
            for file, data in zip(files, (empty, window), strict=True):
                file.write_bytes(data)
            done = subprocess.run([IMAGE / "check-bar.py", *files], capture_output=True, text=True, check=False)
            return (done.stdout + done.stderr).strip()

    def test_name_is_told_from_an_empty_bar_and_from_the_last_program(self) -> None:
        window = self.picture(36, 50)
        self.assertEqual(self.seen(self.picture(36, 60, 80), window), "a new name")
        self.assertEqual(self.seen(window, window), "the name of the last program")
        # The menu icon on the left and the menu on the right are not the name.
        self.assertEqual(self.seen(self.picture(9, 150), window), "no name")
        self.assertIn("check-bar:", self.seen(b"not a picture", window))


if __name__ == "__main__":
    unittest.main()
