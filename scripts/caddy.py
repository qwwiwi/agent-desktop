"""Manage a single leading import, keeping relative imports beside the main file."""
from glob import glob
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

MAIN = Path("/etc/caddy/Caddyfile")
SITE = MAIN.parent / "conf.d/agent-desktop.caddy"
IMPORT = f"import {SITE}\n".encode()
MARK = b"# Managed by agent-desktop\n"
OPTIONS = b"""{
    admin off
    log {
        format filter {
            wrap json
            fields {
                request>uri delete
                request>headers delete
            }
        }
    }
}
"""


def check_options(path, body, seen):
    seen.add(path.resolve())
    for line in body.splitlines():
        words = line.split(b"#", 1)[0].split()
        if words == [b"{"]:
            sys.exit(f"В {path} уже есть глобальный блок. Нужны admin off и фильтр журнала. Установка остановлена.")
        if len(words) >= 2 and words[0] == b"import":
            pattern = path.parent / words[1].decode().strip('"')
            if SITE.match(str(pattern)):
                sys.exit(f"Импорт в {path} уже охватывает {SITE}. Проверьте конфигурацию Caddy.")
            for name in glob(str(pattern)):
                child = Path(name)
                if child.is_file() and child.resolve() not in seen:
                    check_options(child, child.read_bytes(), seen)


def apply(action, domain=""):
    main = MAIN.read_bytes() if MAIN.exists() else b""
    removing = action == "remove"
    count = main.splitlines(keepends=True).count(IMPORT)
    if removing and not count and not SITE.exists():
        return
    if MAIN.is_symlink() or SITE.is_symlink() or (SITE.exists() and not SITE.read_bytes().startswith(MARK)):
        sys.exit(f"Проверьте {MAIN} и {SITE}. Чужой файл или ссылка.")
    if count > 1:
        sys.exit(f"Импорт {SITE} должен быть один.")
    body = b"".join(line for line in main.splitlines(keepends=True) if line != IMPORT)
    if not removing:
        check_options(MAIN, body, set())
    if action == "check":
        return
    target = body if removing else (main if count else IMPORT + main)
    with tempfile.TemporaryDirectory(dir=MAIN.parent) as folder:
        stage = Path(folder)
        candidate = stage / "site"
        if not removing:
            candidate.write_bytes(MARK + OPTIONS + f'''{domain} {{
    header Cache-Control "no-store"
    header Referrer-Policy "no-referrer"
    reverse_proxy 127.0.0.1:8080
}}
'''.encode())
            candidate.chmod(0o644)
        with tempfile.NamedTemporaryFile(dir=MAIN.parent) as preview:
            for line in target.splitlines(keepends=True):
                preview.write(f"import {candidate}\n".encode() if line == IMPORT else line)
            preview.flush()
            subprocess.run(["caddy", "validate", "--adapter", "caddyfile", "--config", preview.name], check=True)

        if (MAIN.read_bytes() if MAIN.exists() else b"") != main:
            sys.exit(f"{MAIN} изменили во время проверки. Повторите запуск.")
        changes = [(SITE, None if removing else candidate)]
        if target != main:
            updated = stage / "main"
            updated.write_bytes(target)
            if MAIN.exists():
                shutil.copymode(MAIN, updated)
                shutil.chown(updated, MAIN.stat().st_uid, MAIN.stat().st_gid)
            changes.append((MAIN, updated))
        restart = ["systemctl", "restart", "caddy"]
        saved = {}
        try:
            for path, replacement in changes:
                path.parent.mkdir(exist_ok=True)
                backup = stage / path.name
                if path.exists():
                    backup.hardlink_to(path)
                saved[path] = backup
                if replacement:
                    replacement.replace(path)
                else:
                    path.unlink(missing_ok=True)
            subprocess.run(restart, check=True)
        except Exception:
            for path, backup in saved.items():
                if backup.exists():
                    backup.replace(path)
                else:
                    path.unlink(missing_ok=True)
            if subprocess.run(restart).returncode:
                sys.exit("Файлы Caddy восстановлены. Проверьте службу Caddy.")
            raise


if __name__ == "__main__":
    apply(*sys.argv[1:])
