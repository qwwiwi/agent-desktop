"""Runs the shell scripts with replacements for docker, apt, dpkg and the browsers."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

IMAGE = Path(__file__).parent.parent
BIN = "/opt/google/chrome/google-chrome"
STATUS = "/run/desk-chrome.status"

# One program for every name: writes down how it was called, then does what the test needs.
TOOL = """#!/usr/bin/env bash
set -euo pipefail
name="$(basename "$0")"
echo "${name} $*" >>"${FAKE}/calls"
package() { cat "${FAKE}/package" 2>/dev/null || echo not-installed; }
case "${name} $*" in
  "dpkg --print-architecture") echo amd64 ;;
  "dpkg "*"--configure -a") [[ "$(package)" != unpacked ]] || echo installed >"${FAKE}/package" ;;
  "dpkg-query "*) package ;;
  "apt-get "*" google-chrome-stable")
    # The real apt-get refuses to work after an interrupted dpkg.
    [[ "$(package)" != unpacked ]] || exit 100
    printf '#!/bin/sh\\necho chrome "$@"\\n' >"${FAKE}@BIN@"
    chmod 755 "${FAKE}@BIN@"
    echo installed >"${FAKE}/package"
    ;;
  "curl "*) while (($#)); do if [[ "$1" == -o ]]; then cp "${FAKE}/offered.asc" "$2"; fi; shift; done ;;
  "pgrep "*) exit 1 ;;
  "docker container inspect "*) exit 1 ;;
esac
""".replace("@BIN@", BIN)


# The three "sed -i" calls of finish.sh that the test needs: macOS has another sed.
GNU_SED = r"""#!/usr/bin/env python3
import re, sys
from pathlib import Path

script, path = sys.argv[2], Path(sys.argv[3])
text = path.read_text()
if script == "/^NoDisplay=/d":
    text = re.sub(r"(?m)^NoDisplay=.*\n", "", text)
elif script.startswith("0,/") and "NoDisplay=true" in script:
    text = text.replace("[Desktop Entry]", "[Desktop Entry]\nNoDisplay=true", 1)
elif script.startswith("s|^Exec=.*|"):
    text = re.sub("(?m)^Exec=.*", script.split("|")[2], text)
else:
    sys.exit(f"unknown script: {script}")
path.write_text(text)
"""


def new_key(name: str) -> tuple[str, str]:
    """Make a key for signatures. Returns its fingerprint and its open half."""
    with tempfile.TemporaryDirectory() as home:  # a short path: the agent of gpg listens inside
        gpg = ["gpg", "--homedir", home, "--batch", "--quiet"]
        subprocess.run(
            [*gpg, "--passphrase", "", "--quick-gen-key", name, "ed25519", "sign", "never"],
            check=True, capture_output=True,
        )  # fmt: skip
        listed = subprocess.check_output([*gpg, "--with-colons", "--list-keys"], text=True)
        shown = subprocess.check_output([*gpg, "--armor", "--export"], text=True)
        subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"], check=False)
    return re.findall(r"(?m)^fpr:+([0-9A-F]{40}):", listed)[0], shown


def double_key(name: str) -> tuple[str, str, str]:
    """A key with a second one inside. Returns both fingerprints and its open half."""
    with tempfile.TemporaryDirectory() as home:
        gpg = ["gpg", "--homedir", home, "--batch", "--quiet", "--pinentry-mode", "loopback", "--passphrase", ""]
        subprocess.run([*gpg, "--quick-gen-key", name, "ed25519", "sign", "never"], check=True, capture_output=True)
        listed = subprocess.check_output([*gpg, "--with-colons", "--list-keys"], text=True)
        (first,) = re.findall(r"(?m)^fpr:+([0-9A-F]{40}):", listed)
        subprocess.run([*gpg, "--quick-add-key", first, "ed25519", "sign", "never"], check=True, capture_output=True)
        listed = subprocess.check_output([*gpg, "--with-colons", "--list-keys"], text=True)
        shown = subprocess.check_output([*gpg, "--armor", "--export"], text=True)
        subprocess.run(["gpgconf", "--homedir", home, "--kill", "all"], check=False)
    _, second = re.findall(r"(?m)^fpr:+([0-9A-F]{40}):", listed)
    return first, second, shown


class ScriptTest(unittest.TestCase):
    """A folder that plays the root of the machine."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tools = self.root / "tools"
        for path in ("tools", "run", "tmp", "etc/apt/sources.list.d", "opt/google/chrome", "usr/bin", "home"):
            (self.root / path).mkdir(parents=True)
        for name in ("dpkg", "dpkg-divert", "dpkg-query", "dpkg-deb", "apt-get", "curl", "sleep", "pgrep", "docker", "notify-send"):
            self.program(self.tools / name, TOOL)

    def program(self, path: Path, text: str) -> None:
        """Write a program."""
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def run_script(self, script: str, *args: str, **variables: str) -> subprocess.CompletedProcess[str]:
        """Run a copy of the script whose system paths lead to the folder."""
        source = (IMAGE / script).read_text(encoding="utf-8")
        copy = self.root / Path(script).name
        self.program(copy, re.sub(r"(?<![\w./}])/(run|etc|opt|usr/bin|var)/(?!env )", rf"{self.root}/\1/", source))
        environment = {
            "PATH": f"{self.tools}:{os.environ['PATH']}",
            "HOME": str(self.root / "home"),
            "FAKE": str(self.root),
            **variables,
        }
        return subprocess.run(
            [str(copy), *args], env=environment, capture_output=True, text=True, timeout=30, check=False
        )

    def calls(self) -> str:
        """Return every call of a replaced program."""
        path = self.root / "calls"
        return path.read_text(encoding="utf-8") if path.exists() else ""


@unittest.skipIf(os.getenv("NO_SOCKETS"), "needs GPG agent socket")
class InstallChromeTest(ScriptTest):
    """Google Chrome comes from the signed repository and an interrupted install is repaired."""

    SCRIPT = "rootfs/usr/local/lib/desk/install-chrome.sh"
    PINNED = "etc/desk/chrome-key"

    @classmethod
    def setUpClass(cls) -> None:
        cls.google, cls.other = (new_key(name) for name in ("Google", "Somebody"))

    def setUp(self) -> None:
        super().setUp()
        self.offer(self.google[1])
        (self.root / self.PINNED).parent.mkdir()
        (self.root / self.PINNED).write_text(f"{self.google[0]}\n", encoding="utf-8")

    def offer(self, *keys: str) -> None:
        """What the server of Google gives out as its key."""
        (self.root / "offered.asc").write_text("".join(keys), encoding="utf-8")

    def refused(self) -> None:
        done = self.run_script(self.SCRIPT)
        self.assertEqual((done.returncode, self.status()), (1, "failed"), done.stderr)
        self.assertFalse((self.root / "etc/apt/keyrings/google-chrome.asc").exists())
        self.assertNotIn("apt-get install", self.calls())

    def test_key_of_somebody_else_is_not_trusted(self) -> None:
        self.offer(self.other[1])
        self.refused()

    def test_pinned_key_inside_the_key_of_somebody_else_is_not_trusted(self) -> None:
        # gpg finds a key by the fingerprint of its second half as well, and gives out the whole.
        first, second, shown = double_key("Somebody")
        (self.root / self.PINNED).write_text(f"{second}\n", encoding="utf-8")
        self.offer(shown)
        self.refused()
        (self.root / self.PINNED).write_text(f"{first}\n", encoding="utf-8")
        self.assertEqual(self.run_script(self.SCRIPT).returncode, 0)  # the key itself is a good one

    def test_nothing_is_installed_without_a_pinned_key(self) -> None:
        (self.root / self.PINNED).write_text("\n", encoding="utf-8")
        self.refused()

    def test_only_the_pinned_key_is_taken_from_the_file(self) -> None:
        self.offer(self.other[1], self.google[1])
        done = self.run_script(self.SCRIPT)
        self.assertEqual((done.returncode, self.status()), (0, "ready"), done.stderr)
        key = self.root / "etc/apt/keyrings/google-chrome.asc"
        listed = subprocess.check_output(
            ["gpg", "--homedir", str(self.root), "--batch", "--with-colons", "--show-keys", str(key)],
            text=True, stderr=subprocess.DEVNULL,
        )  # fmt: skip
        self.assertEqual(re.findall(r"(?m)^fpr:+([0-9A-F]{40}):", listed), [self.google[0]])

    def status(self) -> str:
        """Return what desk-browser will read."""
        return (self.root / STATUS.lstrip("/")).read_text(encoding="utf-8").strip()

    def test_signed_repository(self) -> None:
        done = self.run_script(self.SCRIPT)
        self.assertEqual((done.returncode, self.status()), (0, "ready"), done.stderr)
        key = self.root / "etc/apt/keyrings/google-chrome.asc"
        self.assertTrue(key.exists())
        source = (self.root / "etc/apt/sources.list.d/google-chrome.list").read_text(encoding="utf-8")
        self.assertIn(f"signed-by={key}]", source)
        self.assertNotIn(".deb", self.calls())

    def test_interrupted_install_is_repaired(self) -> None:
        # The container was stopped after unpacking: the program is there, the package is not.
        (self.root / "package").write_text("unpacked\n")
        self.program(self.root / BIN.lstrip("/"), "#!/bin/sh\n")
        done = self.run_script(self.SCRIPT)
        self.assertEqual((done.returncode, self.status()), (0, "ready"), done.stderr)
        self.assertEqual((self.root / "package").read_text().strip(), "installed")

    def test_ready_chrome_is_left_alone(self) -> None:
        (self.root / "package").write_text("installed\n")
        self.program(self.root / BIN.lstrip("/"), "#!/bin/sh\n")
        done = self.run_script(self.SCRIPT)
        self.assertEqual((done.returncode, self.status()), (0, "ready"), done.stderr)
        self.assertNotIn("apt-get", self.calls())


class BrowserTest(ScriptTest):
    """Which browser opens."""

    SCRIPT = "rootfs/usr/local/bin/desk-browser"

    def setUp(self) -> None:
        super().setUp()
        self.program(self.root / BIN.lstrip("/"), "#!/bin/sh\necho chrome\n")
        self.program(self.root / "usr/bin/chromium-browser", "#!/bin/sh\necho chromium\n")

    def opened(self, status: str) -> str:
        """Open the browser and return its name."""
        (self.root / STATUS.lstrip("/")).write_text(f"{status}\n")
        done = self.run_script(self.SCRIPT)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def used(self, profile: str) -> None:
        """Leave the file that a browser writes on its first start."""
        folder = self.root / "home/.config" / profile
        folder.mkdir(parents=True)
        (folder / "Local State").write_text("{}")

    def test_chrome_is_the_default(self) -> None:
        self.assertEqual(self.opened("ready"), "chrome")

    def test_half_installed_chrome_is_not_started(self) -> None:
        self.assertEqual(self.opened("failed"), "chromium")

    def test_client_who_began_in_chromium_stays_there(self) -> None:
        self.used("chromium")
        self.assertEqual(self.opened("ready"), "chromium")

    def test_client_who_began_in_chrome_returns_to_it(self) -> None:
        self.used("google-chrome")
        self.used("chromium")
        self.assertEqual(self.opened("ready"), "chrome")


    def test_larger_text_of_settings_does_not_reach_the_browser(self) -> None:
        self.program(self.root / BIN.lstrip("/"), '#!/bin/sh\necho "look=${GDK_DPI_SCALE}${GTK_THEME}"\n')
        (self.root / STATUS.lstrip("/")).write_text("ready\n")
        done = self.run_script(self.SCRIPT, GDK_DPI_SCALE="1.35", GTK_THEME="Desk-Light-Settings")
        self.assertEqual(done.stdout.strip(), "look=")


class SettingsTest(ScriptTest):
    """How Settings opens and which pages it has."""

    HIDDEN = {
        "xfce-wm-settings",
        "xfce-wmtweaks-settings",
        "xfce-workspaces-settings",
        "xfce-session-settings",
        "xfce4-color-settings",
        "panel-preferences",
    }

    def opened(self, mode: str, **sizes: str) -> tuple[str, dict[str, str]]:
        """Open Settings in this layout and return the size of its text and the saved window size."""
        store = self.root / "store"
        store.mkdir(exist_ok=True)
        for name, value in sizes.items():
            (store / name).write_text(value)
        self.program(
            self.tools / "xfconf-query",
            '#!/usr/bin/env bash\nfile="${FAKE}/store/${4##*[-/]}"\n'
            'if [[ "${5:-}" == -n ]]; then printf %s "$9" >"${file}"; else [[ ! -e "${FAKE}/silent" ]] && cat "${file}"; fi\n',
        )
        self.program(
            self.tools / "desk-unset",
            '#!/usr/bin/env bash\n[[ ! -e "${FAKE}/silent" && ! -e "${FAKE}/store/${2##*[-/]}" ]]\n',
        )
        self.program(self.root / "usr/bin/xfce4-settings-manager", '#!/bin/sh\necho "${GDK_DPI_SCALE:-usual} $*"\n')
        state = self.root / "home/.local/state/desk"
        state.mkdir(parents=True, exist_ok=True)
        (state / "layout.json").write_text(json.dumps({"mode": mode, "pending": None, "saved": {}}))
        done = self.run_script("rootfs/usr/local/bin/desk-settings", "--dialog")
        self.assertEqual(done.returncode, 0, done.stderr)
        scale, argument = done.stdout.split()
        self.assertEqual(argument, "--dialog")
        return scale, {path.name: path.read_text() for path in store.iterdir()}

    def test_text_is_larger_on_a_narrow_screen_only(self) -> None:
        for mode, scale in {
            "phone-portrait": "1.35",
            "phone-landscape": "1.2",
            "narrow": "1.2",
            "desktop": "usual",
        }.items():
            with self.subTest(mode):
                self.assertEqual(self.opened(mode)[0], scale)

    def test_two_columns_on_a_wide_phone_unless_the_client_has_another_theme(self) -> None:
        self.opened("phone-portrait")
        self.program(self.root / "usr/bin/xfce4-settings-manager", '#!/bin/sh\necho "${GTK_THEME:-own}"\n')
        self.program(self.tools / "xprop", '#!/bin/sh\necho "_NET_DESKTOP_GEOMETRY(CARDINAL) = ${SCREEN}, 850"\n')
        for screen, theme, expected in (
            ("592", "Desk-Light", "Desk-Light-Settings"),
            ("592", "Adwaita", "own"),
            ("392", "Desk-Light", "own"),
        ):
            with self.subTest(f"{screen} {theme}"):
                (self.root / "store/ThemeName").write_text(theme)
                done = self.run_script("rootfs/usr/local/bin/desk-settings", SCREEN=screen)
                self.assertEqual(done.stdout.strip(), expected, done.stderr)
        self.assertIn("/Desk-Light-Settings/gtk-3.0/gtk.css", (IMAGE / "build/themes.sh").read_text(encoding="utf-8"))

    def test_first_window_on_a_computer_is_not_higher_than_its_pages(self) -> None:
        self.assertEqual(self.opened("desktop")[1], {"width": "640", "height": "480"})

    def test_size_saved_by_the_client_stays(self) -> None:
        # The first one is met right after an update of the image.
        # An upright one may be left by a phone, but nothing proves it.
        for width, height in (("580", "640"), ("592", "730"), ("600", "700"), ("900", "420"), ("500", "720")):
            with self.subTest(f"{width}x{height}"):
                shutil.rmtree(self.root / "home", ignore_errors=True)
                own = {"width": width, "height": height}
                self.assertEqual(self.opened("desktop", **own)[1], own)

    def test_size_that_cannot_be_read_is_not_replaced(self) -> None:
        (self.root / "silent").write_text("")
        own = {"width": "900", "height": "420"}
        self.assertEqual(self.opened("desktop", **own)[1], own)

    def test_watcher_uses_the_same_window_size(self) -> None:
        wrapper = (IMAGE / "rootfs/usr/local/bin/desk-settings").read_text(encoding="utf-8")
        watcher = (IMAGE / "rootfs/usr/local/lib/desk/desk_layout.py").read_text(encoding="utf-8")
        size = re.search(r"WIDTH=(\d+) HEIGHT=(\d+)", wrapper)
        assert size is not None
        self.assertIn(f"SETTINGS_SIZE = ({size[1]}, {size[2]})", watcher)

    def test_build_hides_the_technical_pages_and_keeps_the_others(self) -> None:
        apps, programs = self.root / "applications", self.root / "bin"
        apps.mkdir()
        programs.mkdir()
        finish = (IMAGE / "build/finish.sh").read_text(encoding="utf-8")
        pages = set(re.findall(r"^  ([\w.-]+):[a-z-]+$", finish, re.MULTILINE))
        self.assertGreater(len(pages), 14)
        for page in (*pages, "xfce-settings-manager"):
            (apps / f"{page}.desktop").write_text(f"[Desktop Entry]\nExec={page}\nCategories=X-XFCE-SettingsDialog;\n")
        self.program(self.tools / "sed", GNU_SED)
        functions = finish.split('\ncase "${1:-}" in')[0]
        functions = functions.replace("/usr/share/applications", str(apps)).replace("/usr/local/bin", str(programs))
        done = subprocess.run(
            ["bash", "-c", f"{functions}\nsettings_pages"],
            env={"PATH": f"{self.tools}:{os.environ['PATH']}"},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual({path.stem for path in apps.iterdir() if "NoDisplay=true" in path.read_text()}, self.HIDDEN)
        for page in self.HIDDEN:
            # The program still starts by its name.
            self.assertIn(f"Exec={page}\n", (apps / f"{page}.desktop").read_text())
        self.assertIn("Exec=xfce4-settings-manager\n", (apps / "xfce-settings-manager.desktop").read_text())
        self.assertEqual(os.readlink(programs / "xfce4-settings-manager"), "desk-settings")


class UnsetTest(ScriptTest):
    """desk-unset believes only a clear answer."""

    def unset(self, exists: str, code: int) -> bool:
        """Ask about a value of Files.

        Args:
            exists: What gdbus prints.
            code: How gdbus ends.
        """
        self.program(self.tools / "gdbus", f"#!/bin/sh\necho '{exists}'\nexit {code}\n")
        # A list that was cut off: it names a channel of every desktop, but not the one asked for.
        self.program(self.tools / "xfconf-query", "#!/bin/sh\nprintf 'Channels:\\n  xsettings\\n'\nexit 1\n")
        return self.run_script("rootfs/usr/local/bin/desk-unset", "thunar", "/last-side-pane").returncode == 0

    def test_only_a_clear_answer_counts(self) -> None:
        for exists, code, unset in (
            ("(false,)", 0, True),
            ("(true,)", 0, False),
            # No answer, a part of one and an answer of a program that has failed.
            ("", 0, False),
            ("", 1, False),
            ("(fal", 0, False),
            ("(false,)", 1, False),
        ):
            with self.subTest(exists=exists, code=code):
                self.assertEqual(self.unset(exists, code), unset)


class RunTest(ScriptTest):
    """The origin that may open the stream."""

    def test_default_origin_is_the_local_address(self) -> None:
        done = self.run_script("run.sh", DESK_PORT="3400")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("--env SELKIES_ALLOWED_ORIGINS=http://127.0.0.1:3400 ", self.calls())

    def test_own_origin(self) -> None:
        self.run_script("run.sh", DESK_ORIGIN="https://our.domain")
        self.assertIn("--env SELKIES_ALLOWED_ORIGINS=https://our.domain ", self.calls())

    def test_wide_origin_is_refused(self) -> None:
        for origin in ("*", "null", "https://*.our.domain", "https://our.domain/", "https://a.b,https://c.d"):
            with self.subTest(origin):
                self.assertEqual(self.run_script("run.sh", DESK_ORIGIN=origin).returncode, 2)
        self.assertNotIn("docker run", self.calls())

    def test_image_default_is_not_everybody(self) -> None:
        dockerfile = (IMAGE / "Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(
            re.findall(r"SELKIES_ALLOWED_ORIGINS=(\S+)", dockerfile), ["http://127.0.0.1:3200"]
        )


class BuildTest(ScriptTest):
    """The flag of a release build."""

    PINS = {
        "NODE_VERSION": "22.99.1", "NODE_SHA256": "a" * 64,
        "CLAUDE_VERSION": "9.8.7", "CLAUDE_SHA256": "e" * 64, "CHROME_KEY": "F" * 40,
    }  # fmt: skip

    def start(self, *args: str, **pins: str) -> subprocess.CompletedProcess[str]:
        """Run build.sh with these pins."""
        versions = (IMAGE / "versions.env").read_text(encoding="utf-8")
        for name, value in (self.PINS | pins).items():
            versions, found = re.subn(rf"(?m)^{name}=.*$", f"{name}={value}", versions)
            self.assertEqual(found, 1, name)
        (self.root / "versions.env").write_text(versions, encoding="utf-8")
        return self.run_script("build.sh", *args)

    def build(self, *args: str, node: tuple[str, str] = ("22.99.1", "a" * 64)) -> str:
        """Run build.sh and return the call of docker build."""
        done = self.start(*args, NODE_VERSION=node[0], NODE_SHA256=node[1])
        self.assertEqual(done.returncode, 0, done.stderr)
        return self.calls().split("docker build", 1)[1].splitlines()[0]

    def test_release_does_not_use_the_cache(self) -> None:
        call = self.build("--release", "agent-desktop:1")
        self.assertIn(" --no-cache ", call)
        self.assertIn("-t agent-desktop:1 ", call)

    def test_everyday_build_uses_the_cache(self) -> None:
        self.assertNotIn("--no-cache", self.build())

    def test_pinned_node_is_not_looked_up(self) -> None:
        self.assertIn(f"NODE_VERSION=22.99.1 --build-arg NODE_SHA256={'a' * 64} ", self.build())
        self.assertNotIn("nodejs.org", self.calls())

    def nodejs_org(self, answer: str) -> None:
        """What the list of sums there says."""
        (self.root / "sums").write_text(answer, encoding="utf-8")
        self.program(
            self.tools / "curl",
            f'#!/bin/sh\necho "curl $*" >>"{self.root}/calls"\ncat "{self.root}/sums"\n',
        )

    def test_empty_node_takes_the_newest_and_pins_it(self) -> None:
        kinds = (("b", "linux-arm64.tar.gz"), ("c", "linux-x64.tar.gz"), ("d", "linux-x64.tar.xz"))
        self.nodejs_org("".join(f"{one * 64}  node-v22.98.7-{kind}\n" for one, kind in kinds))
        self.assertIn(f"NODE_VERSION=22.98.7 --build-arg NODE_SHA256={'c' * 64} ", self.build(node=("", "")))
        self.assertIn("https://nodejs.org/dist/latest-v22.x/", self.calls())
        pinned = (self.root / "versions.env").read_text(encoding="utf-8")
        self.assertIn(f"\nNODE_VERSION=22.98.7\nNODE_SHA256={'c' * 64}\n", pinned)

    def test_wrong_node_stops_an_everyday_build_too(self) -> None:
        # Only an empty pin asks for the newest one. A slip in it would be gone without a word.
        self.nodejs_org(f"{'c' * 64}  node-v22.98.7-linux-x64.tar.gz\n")
        for version, checksum in (
            ("22.99.1", "a" * 63), ("22.99.1", "A" * 64), ("22.99.1", ""), ("", "a" * 64),
            ("22", "a" * 64), ("v22.99.1", "a" * 64), ("20.1.1", "a" * 64),
        ):  # fmt: skip
            with self.subTest(version=version, checksum=checksum):
                done = self.start(NODE_VERSION=version, NODE_SHA256=checksum)
                self.assertEqual(done.returncode, 1)
                self.assertIn("NODE_", done.stderr)
                self.assertEqual(self.calls(), "")
                pinned = (self.root / "versions.env").read_text(encoding="utf-8")
                self.assertIn(f"\nNODE_VERSION={version}\nNODE_SHA256={checksum}\n", pinned)

    def test_answer_without_a_sum_stops_the_build(self) -> None:
        self.nodejs_org("<html>moved</html>\n")
        with self.assertRaises(AssertionError):
            self.build(node=("", ""))
        self.assertNotIn("docker build", self.calls())

    def test_missing_pin_stops_the_build_and_is_named(self) -> None:
        wrong = (
            ("CLAUDE_VERSION", ""), ("CLAUDE_VERSION", "stable"), ("CLAUDE_VERSION", "latest"),
            ("CLAUDE_SHA256", ""), ("CLAUDE_SHA256", "abc"), ("CHROME_KEY", ""), ("CHROME_KEY", "D38B4796"),
            # The right thing inside of something longer is not the right thing.
            ("CLAUDE_VERSION", "9.8.7-beta"), ("CLAUDE_VERSION", "v9.8.7"),
            ("CLAUDE_SHA256", "e" * 65), ("CHROME_KEY", "0x" + "F" * 40), ("CHROME_KEY", "F" * 41),
        )  # fmt: skip
        for name, value in wrong:
            with self.subTest(name=name, value=value):
                done = self.start(**{name: value})
                self.assertEqual(done.returncode, 1)
                self.assertIn(name, done.stderr)
                self.assertNotIn("docker", self.calls())

    def test_release_looks_up_no_pin_by_itself(self) -> None:
        # What a release is made of has been looked at and committed before.
        for name in ("NODE_VERSION", "NODE_SHA256", "BASE_DIGEST"):
            with self.subTest(name):
                done = self.start("--release", **{name: ""})
                self.assertEqual(done.returncode, 1)
                self.assertIn(name, done.stderr)
                self.assertEqual(self.calls(), "")

    def test_pins_reach_the_build(self) -> None:
        call = self.build()
        for name in ("CLAUDE_VERSION", "CLAUDE_SHA256", "CHROME_KEY"):
            self.assertIn(f"--build-arg {name}={self.PINS[name]} ", call)

    def test_unknown_flag_is_refused(self) -> None:
        self.assertEqual(self.run_script("build.sh", "--relase").returncode, 2)
        self.assertNotIn("docker build", self.calls())


class AgentTest(ScriptTest):
    """The program of Claude Code gets into the image only if it is the pinned one."""

    def check(self, *, version: str = "9.8.7", content: bytes = b"the program") -> int:
        """Run the check of build/check-agent.sh on a folder with one program."""
        given = self.root / "in"
        shutil.rmtree(given, ignore_errors=True)
        given.mkdir()
        (given / version).write_bytes(content)
        return self.look()

    def look(self) -> int:
        """Run the check on what lies there."""
        pinned = hashlib.sha256(b"the program").hexdigest()
        folders = (str(self.root / "in"), str(self.root / "out"))
        return self.run_script(
            "build/check-agent.sh", *folders, CLAUDE_VERSION="9.8.7", CLAUDE_SHA256=pinned
        ).returncode

    def test_pinned_program_is_taken(self) -> None:
        self.assertEqual(self.check(), 0)
        taken = self.root / "out/9.8.7"
        self.assertEqual((taken.read_bytes(), taken.stat().st_mode & 0o777), (b"the program", 0o755))

    def test_anything_else_is_refused(self) -> None:
        self.assertNotEqual(self.check(content=b"another program"), 0)
        self.assertNotEqual(self.check(version="9.8.8"), 0)
        self.assertEqual(self.check(), 0)
        shutil.rmtree(self.root / "out")
        (self.root / "in/.more").touch()
        self.assertNotEqual(self.look(), 0)
        self.assertFalse((self.root / "out").exists())

    def test_link_to_the_right_program_is_refused(self) -> None:
        # What it leads to may be another file by the time it is copied.
        self.assertEqual(self.check(), 0)
        shutil.rmtree(self.root / "out")
        (self.root / "in/9.8.7").rename(self.root / "elsewhere")
        (self.root / "in/9.8.7").symlink_to(self.root / "elsewhere")
        self.assertNotEqual(self.look(), 0)
        self.assertFalse((self.root / "out").exists())

    def test_check_runs_where_the_installer_never_was(self) -> None:
        # It could have replaced sha256sum there.
        stages = re.split(r"(?m)^FROM ", (IMAGE / "Dockerfile").read_text(encoding="utf-8"))
        (stage,) = (text for text in stages if "RUN /build/check-agent.sh" in text)
        self.assertTrue(stage.startswith("base AS claude-checked\n"))
        self.assertNotIn("fetch-agent", stage)
        self.assertIn("COPY --from=claude-checked /out/ /opt/desk/claude/\n", stages[-1])
        self.assertNotIn("--from=claude ", stages[-1])


class NodeTest(ScriptTest):
    """Node.js gets into the image only if it is the pinned archive."""

    def fetch(self, *, changed: bool) -> subprocess.CompletedProcess[str]:
        """Run build/fetch-node.sh. nodejs.org gives out the archive of the pin, or another one."""
        name = "node-v22.99.1-linux-x64"
        inside = self.root / "made" / name
        (inside / "bin").mkdir(parents=True)
        (inside / "lib/node_modules/npm").mkdir(parents=True)
        (inside / "LICENSE").write_text("free", encoding="utf-8")
        self.program(inside / "bin/node", "#!/bin/sh\necho v22.99.1\n")
        archive = self.root / "offered.asc"  # what the replaced curl gives out
        subprocess.run(["tar", "-czf", str(archive), "-C", str(self.root / "made"), name], check=True)
        pinned = hashlib.sha256(archive.read_bytes()).hexdigest()
        if changed:
            (inside / "bin/node").write_text("#!/bin/sh\necho another\n", encoding="utf-8")
            subprocess.run(["tar", "-czf", str(archive), "-C", str(self.root / "made"), name], check=True)
        self.program(self.tools / "chown", "#!/bin/sh\n")
        script = (IMAGE / "build/fetch-node.sh").read_text(encoding="utf-8")
        copy = self.root / "fetch-node.sh"
        self.program(copy, re.sub(r"(?<![\w}])/out\b", f"{self.root}/out", script))
        return subprocess.run(
            [str(copy)], capture_output=True, text=True, timeout=30, check=False,
            env={"PATH": f"{self.tools}:{os.environ['PATH']}", "FAKE": str(self.root),
                 "NODE_VERSION": "22.99.1", "NODE_SHA256": pinned},
        )  # fmt: skip

    def test_pinned_archive_is_taken(self) -> None:
        done = self.fetch(changed=False)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("v22.99.1", done.stdout)
        self.assertIn("https://nodejs.org/dist/v22.99.1/node-v22.99.1-linux-x64.tar.gz", self.calls())
        self.assertTrue((self.root / "out/usr/local/bin/node").exists())

    def test_another_archive_is_refused(self) -> None:
        self.assertNotEqual(self.fetch(changed=True).returncode, 0)
        self.assertFalse((self.root / "out").exists())


class NotificationTest(unittest.TestCase):
    """desk-browser tells about the first install with notify-send."""

    def test_notify_send_is_in_the_image(self) -> None:
        self.assertIn(" libnotify-bin ", (IMAGE / "Dockerfile").read_text(encoding="utf-8"))
        self.assertIn(" /usr/bin/notify-send", (IMAGE / "build/finish.sh").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
