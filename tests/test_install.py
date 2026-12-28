"""Run copies with all host paths redirected and external commands stubbed."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

STUB = r'''#!/bin/bash
cmd=${0##*/}
ROOT=${ROOT:-$(dirname "$(dirname "$0")")}
echo "$cmd $*" >> "$ROOT/log"
case "$cmd $*" in
  "dpkg --print-architecture") echo amd64 ;;
  "stat -Lc "*) echo 0:600 ;;
  "dig "*' A') echo "${DNS:-192.0.2.1}" ;;
  "ip "*) echo 'a b c 192.0.2.1/24' ;;
  "curl "*docker.com*) echo sample > "${!#}" ;;
  "curl "*http_code*) echo 401 ;;
  "gpg "*) echo pub:::::::::; echo "fpr:::::::::${PIN:-9DC858229FC7DD38854AE2D88D81803C0EBFCD88}:" ;;
  "python3 -m venv "*) mkdir -p "$3/bin"; ln -sf "$ROOT/bin/apt-get" "$3/bin/pip" ;;
  "python3 "*) exec "$REALPY" "$@" ;;
  "docker version"*) echo 28 ;;
  "docker container inspect"*) exit 1 ;;
  "docker image inspect"*) if [[ -f $ROOT/built ]]; then echo new; else echo old; fi ;;
  "docker volume inspect"*) echo "${LABEL:-unknown}" ;;
  "docker port "*) printf '3000/tcp -> 127.0.0.1:3200\n3001/tcp -> 127.0.0.1:3201\n' ;;
  "docker exec "*desk-chrome.status*) [[ $* == *installing* ]] ;;
  "systemd-run "*) [[ $FAIL != menu ]] ;;
  "caddy validate "*)
    if [[ $FAIL == edit ]]; then echo "# someone else" >> "$ROOT/etc/caddy/Caddyfile"; fi
    [[ $FAIL != validate ]] ;;
  "systemctl restart caddy") [[ $FAIL != restart ]] ;;
  "build.sh "*) touch "$ROOT/built"; [[ $FAIL != build ]] ;;
  "nproc "*) echo 4 ;;
esac
'''


class Installer(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(tmp.cleanup)
        root = self.root = Path(tmp.name)
        for folder in ("bin", "etc/caddy", "etc/systemd/system", "etc/apt/sources.list.d",
                       "etc/agent-desktop", "desk/rootfs", "scripts"):
            (root / folder).mkdir(parents=True)
        (root / "etc/os-release").write_text('ID=ubuntu\nVERSION_ID="24.04"\n')
        self.main = root / "etc/caddy/Caddyfile"
        self.main.write_text("example.org {\n respond ok\n}\n")
        self.site = self.main.parent / "conf.d/agent-desktop.caddy"
        self.config = root / "etc/agent-desktop/config.env"
        self.config.write_text("previous\n")
        self.log = root / "log"
        self.log.touch()
        for path in [Path("install.sh"), Path("uninstall.sh"), *Path("scripts").glob("caddy*.py")]:
            code = path.read_text().replace("$EUID", "0")
            for base in ("/etc/", "/opt/"):
                code = code.replace(base, str(root) + base)
            (root / path).write_text(code)
        (root / "web").mkdir()
        for name in ("app.py", "agent-desktop.service", "viewer.html"):
            shutil.copy(Path("web") / name, root / "web")
        shutil.copy("desk/run.sh", root / "desk")
        for cmd in ("dpkg stat apt-get dig ip curl gpg python3 docker systemctl systemd-run "
                    "caddy sleep nproc").split():
            path = root / "bin" / cmd
            path.write_text(STUB)
            path.chmod(0o755)
        (root / "desk/build.sh").symlink_to(root / "bin/docker")

    def invoke(self, script="install.sh", *args, **env):
        return subprocess.run(["bash", script, *args], cwd=self.root, text=True, capture_output=True,
                              input="desk.example.org\n0:synthetic\n42\n",
                              env=dict(ROOT=str(self.root), PATH=f"{self.root}/bin:{os.environ['PATH']}",
                                       REALPY=shutil.which("python3"), **env))

    def install(self, **env):
        self.config.unlink(missing_ok=True)
        return self.invoke(**env)

    def test_sites(self):
        original = self.main.read_bytes()
        self.install()
        self.assertIn(original, self.main.read_bytes())
        self.assertIn("desk.example.org", self.site.read_text())
        extra = b"shop.example.org {\n respond ok\n}\n"
        with self.main.open("ab") as stream:
            stream.write(extra)
        self.main.write_bytes(b"# header\n" + self.main.read_bytes())
        before = self.main.stat().st_ino
        self.install()
        self.assertEqual(self.main.stat().st_ino, before)
        self.assertEqual(self.main.read_text().count("import "), 1)
        self.assertEqual(self.invoke("uninstall.sh").returncode, 0)
        self.assertEqual(self.main.read_bytes(), b"# header\n" + original + extra)
        self.assertFalse(self.site.exists())

    def test_rollback(self):
        original = self.main.read_bytes()
        for fail in ("validate", "restart"):
            with self.subTest(fail=fail):
                self.assertNotEqual(self.install(FAIL=fail).returncode, 0)
                self.assertIn("caddy validate", self.log.read_text())
                self.assertEqual(self.main.read_bytes(), original)
                self.assertFalse(self.site.exists())

    def test_edit_during_check(self):
        for run in (self.install, lambda **env: self.invoke("uninstall.sh", **env)):
            before = self.main.read_bytes()
            self.assertNotEqual(run(FAIL="edit").returncode, 0)
            self.assertEqual(self.main.read_bytes(), before + b"# someone else\n")
            self.assertEqual(self.install().returncode, 0)

    def test_existing_site_rollback(self):
        self.assertEqual(self.install().returncode, 0)
        self.site.write_bytes(self.site.read_bytes() + b"# previous version\n")
        old = self.main.read_bytes(), self.site.read_bytes()
        for action in ("install.sh", "uninstall.sh"):
            for fail in ("validate", "restart"):
                with self.subTest(action=action, fail=fail):
                    self.assertNotEqual(self.invoke(action, FAIL=fail).returncode, 0)
                    self.assertEqual((self.main.read_bytes(), self.site.read_bytes()), old)

    def test_globals(self):
        self.main.write_text("# existing\n{\n admin localhost:2019\n}\n")
        self.install()
        self.assertNotIn("apt-get", self.log.read_text())

    def test_import_conflict(self):
        for line in ("import conf.d/*.caddy", "import options"):
            with self.subTest(line=line):
                self.main.write_text(line + "\n")
                (self.main.parent / "options").write_text("{\n admin localhost:2019\n}\n")
                self.assertNotEqual(self.install().returncode, 0)
                self.assertNotIn("apt-get", self.log.read_text())

    def test_rotation(self):
        self.install(FAIL="build")
        calls = self.log.read_text()
        self.assertIn("restart agent-desktop", calls)
        self.assertLess(calls.index("restart agent-desktop"), calls.index("build.sh"))
        self.assertTrue(self.config.exists())

    def test_bad_settings(self):
        for env in (dict(DNS="192.0.2.2"), dict(FAIL="menu")):
            with self.subTest(env=env):
                self.config.write_text("previous\n")
                candidate = self.root / "candidate"
                candidate.write_text("DOMAIN=desk.example.org\nBOT_TOKEN=0:synthetic\nOWNER_ID=42\n")
                self.assertNotEqual(self.invoke("install.sh", "candidate", **env).returncode, 0)
                self.assertTrue(self.config.read_text() == "previous\n")

    def test_home(self):
        self.invoke("uninstall.sh", "--delete-home")
        self.assertNotIn("volume rm", self.log.read_text())
        self.invoke("uninstall.sh", "--delete-home", LABEL="agent-desktop")
        self.assertIn("volume rm agent-desktop-home", self.log.read_text())

    def test_key(self):
        self.install(PIN="0" * 40)
        self.assertFalse((self.root / "etc/apt/keyrings/docker.asc").exists())

    def test_download(self):
        fetch = Path("desk/build/fetch-agent.sh").read_text()
        self.assertNotIn("install.sh", fetch)
        self.assertIn("linux-x64/claude", fetch)

    def test_modes(self):
        file = self.root / "desk/rootfs/program"
        file.touch(mode=0o700)
        self.install(FAIL="build")
        self.assertEqual(file.stat().st_mode & 0o777, 0o755)
        self.assertIn("(\numask 077", Path("README.md").read_text())

    def test_wording(self):
        self.assertIn("dGhlIHNhbXBsZSBub25jZQ==", Path("desk/check-lib.sh").read_text())
        self.assertIn("вы", next(line for line in Path("README.md").read_text().splitlines() if "Ratsia" in line))

    def test_start(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ещё устанавливается", result.stdout)
        calls = self.log.read_text()
        for item in ("volume create --label", "--cap-drop NET_RAW", "--cap-drop MKNOD",
                     "--cpus 3", "Lock::Timeout=300", "image rm old"):
            self.assertIn(item, calls)
        self.assertLess(calls.index("docker run"), calls.index("image rm old"))
        self.assertIn("MemoryMax=", Path("web/agent-desktop.service").read_text())
