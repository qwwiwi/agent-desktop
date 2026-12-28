#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
export PYTHONDONTWRITEBYTECODE=1
for script in ./*.sh scripts/*.sh desk/*.sh desk/build/*.sh desk/rootfs/{custom-cont-init.d/*,usr/local/bin/*,usr/local/lib/desk/*.sh,etc/s6-overlay/s6-rc.d/*/run}; do
  [[ -f "$script" ]] && bash -n "$script"
done
ruff check --no-cache web tests desk scripts
shellcheck install.sh uninstall.sh scripts/check.sh desk/run.sh desk/build.sh
sed -n '/^<script>$/,/^<\/script>$/p' web/viewer.html | sed '1d;$d' | node --check
python3 -m unittest discover -s tests -v
python3 -m unittest discover -s desk/tests
