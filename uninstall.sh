#!/usr/bin/env bash
set -euo pipefail
[[ $EUID == 0 ]] || { echo "Нужны права root."; exit 1; }
if (( $# > 1 )) || [[ -n ${1:-} && $1 != --delete-home ]]; then
  echo "uninstall.sh [--delete-home]"
  exit 2
fi
python3 "$(dirname "$0")/scripts/caddy.py" remove
unit=/etc/systemd/system/agent-desktop.service
if [[ -f $unit ]]; then
  systemctl disable --now agent-desktop
  unlink "$unit"
  systemctl daemon-reload
fi
if docker container inspect agent-desktop >/dev/null 2>&1; then
  docker stop -t 45 agent-desktop
  docker container rm agent-desktop
fi
if docker image inspect agent-desktop:local >/dev/null 2>&1; then
  docker image rm agent-desktop:local
fi
python3 - <<'PY'
import shutil
from pathlib import Path
for directory in (Path('/opt/agent-desktop'), Path('/etc/agent-desktop')):
    if directory.exists():
        shutil.rmtree(directory)
PY
if [[ ${1:-} == --delete-home ]]; then
  if [[ $(docker volume inspect --format '{{index .Labels "project"}}' agent-desktop-home) == agent-desktop ]]; then
    echo "Удаляю том agent-desktop-home со всеми файлами."
    docker volume rm agent-desktop-home
  else
    echo "Том agent-desktop-home не найден или нет метки project=agent-desktop. Том не удалён." >&2
    exit 1
  fi
else
  echo "Домашняя папка сохранена в agent-desktop-home."
fi
echo "Docker и Caddy остаются. Уберите кнопку меню в BotFather."
