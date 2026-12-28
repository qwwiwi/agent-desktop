#!/usr/bin/env bash
set +x
set -euo pipefail
umask 022
cd "$(dirname "$0")"
fail() { echo "Ошибка. $*" >&2; exit 1; }
trap 'echo "Установка прервана на строке $LINENO. Исправьте ошибку выше и повторите запуск." >&2' ERR
[[ $EUID == 0 ]] || fail "Нужны права root."
if ! grep -qx 'ID=ubuntu' /etc/os-release || ! grep -qx 'VERSION_ID="24.04"' /etc/os-release ||
   [[ $(dpkg --print-architecture) != amd64 ]]; then
  fail "Нужна Ubuntu 24.04 amd64."
fi
config=/etc/agent-desktop/config.env
app=/opt/agent-desktop
source_file=${1:-$config}
unset DOMAIN BOT_TOKEN OWNER_ID
if [[ -f $source_file ]]; then
  [[ $(stat -Lc '%u:%a' "$source_file") == 0:600 ]] || fail "Файл настроек должен принадлежать root и иметь права 600."
  while IFS='=' read -r field value || [[ -n $field ]]; do
    case $field in
      DOMAIN) DOMAIN=$value ;;
      BOT_TOKEN) BOT_TOKEN=$value ;;
      OWNER_ID) OWNER_ID=$value ;;
      '') ;;
      *) fail "Неизвестная строка в файле настроек." ;;
    esac
  done < "$source_file"
elif (($#)); then
  fail "Файл настроек не найден."
else
  read -rp 'Домен без https://  ' DOMAIN
  read -rsp 'Токен бота (ввод скрыт)  ' BOT_TOKEN
  echo
  read -rp 'Числовой Telegram ID владельца  ' OWNER_ID
fi
[[ ${DOMAIN:-} =~ ^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$ ]] || fail "Проверьте домен."
[[ ${BOT_TOKEN:-} =~ ^[0-9]+:[A-Za-z0-9_-]+$ ]] || fail "Проверьте токен."
[[ ${OWNER_ID:-} =~ ^[1-9][0-9]{0,18}$ ]] || fail "Проверьте ID."
python3 scripts/caddy.py check
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=300 update
apt-get -o DPkg::Lock::Timeout=300 install -y ca-certificates curl dnsutils iproute2 python3-venv gnupg
address=$(dig +short "$DOMAIN" A)
if [[ ! $address =~ ^[0-9.]+$ ]] || ! ip -o -4 addr show scope global | awk '{split($4,a,"/");print a[1]}' | grep -Fxq "$address"; then
  fail "Нужна одна запись A с публичным IPv4 этого сервера. Проверьте DOMAIN в $source_file."
fi
ipv6=$(dig +short "$DOMAIN" AAAA)
[[ -z $ipv6 ]] || fail "Уберите запись AAAA для этого имени. Проверьте DOMAIN в $source_file."
echo "DNS совпадает с адресом сервера."
install -d -m 755 /etc/apt/keyrings
install -d -m 700 /etc/agent-desktop
tmpdir=$(mktemp -d /etc/agent-desktop/stage.XXXXXX)
trap 'python3 -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$tmpdir"' EXIT
curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o "$tmpdir/docker.asc"
fingerprint=$(gpg --homedir "$tmpdir" --batch --with-colons --show-keys "$tmpdir/docker.asc" |
  awk -F: '$1=="pub" {primary=1} $1=="fpr" && primary {print $10; primary=0}')
[[ $fingerprint == 9DC858229FC7DD38854AE2D88D81803C0EBFCD88 ]] || fail "Отпечаток ключа Docker не совпадает."
install -m 644 "$tmpdir/docker.asc" /etc/apt/keyrings/docker.asc
echo 'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable' > /etc/apt/sources.list.d/docker.list
apt-get -o DPkg::Lock::Timeout=300 update
apt-get -o DPkg::Lock::Timeout=300 install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin caddy
systemctl enable --now docker
version=$(docker version --format '{{.Server.Version}}')
dpkg --compare-versions "$version" ge 28.0.0 || fail "Требуется Docker 28 или новее."

install -d -m 755 "$app"
python3 -m venv "$app/venv"
"$app/venv/bin/pip" install --require-hashes -r web/requirements.lock
install -m 644 web/app.py web/viewer.html "$app/"
install -m 644 web/agent-desktop.service /etc/systemd/system/
systemctl daemon-reload
tmp=$(mktemp "$tmpdir/config.XXXXXX")
printf 'DOMAIN=%s\nBOT_TOKEN=%s\nOWNER_ID=%s\n' "$DOMAIN" "$BOT_TOKEN" "$OWNER_ID" > "$tmp"
unset BOT_TOKEN value
systemd-run --quiet --wait --collect -p "EnvironmentFile=$tmp" -p DynamicUser=yes \
  "$app/venv/bin/python" -IB "$app/app.py" menu || fail "Не удалось задать меню. Проверьте токен в $source_file и доступ к Telegram."

mv -f "$tmp" "$config"
systemctl enable agent-desktop
systemctl restart agent-desktop

chmod -R u=rwX,go=rX desk/rootfs
previous=$(docker image inspect --format '{{.Id}}' agent-desktop:local 2>/dev/null || true)
desk/build.sh --release agent-desktop:local
if docker container inspect agent-desktop >/dev/null 2>&1; then
  docker stop -t 45 agent-desktop
  docker container rm agent-desktop
fi
env -i PATH="$PATH" DESK_ORIGIN="https://$DOMAIN" DESK_IMAGE=agent-desktop:local DESK_MEMORY=5g desk/run.sh
python3 scripts/caddy.py install "$DOMAIN"
systemctl enable caddy

echo "Проверка. DNS и меню Telegram настроены."
failed=0
check() {
  local name=$1
  shift
  if "$@"; then echo "OK  $name"; else echo "Сбой  $name"; failed=1; fi
}
wait_for() {
  local i
  for ((i=0;i<60;i++)); do
    if "$@"; then return 0; fi
    sleep 2
  done
  return 1
}
local_page() { curl --max-time 4 -fs -o /dev/null http://127.0.0.1:3200/; }
https_page() { curl --resolve "$DOMAIN:443:127.0.0.1" --max-time 4 -fs -o /dev/null "https://$DOMAIN/app"; }
locked() { [[ $(curl -s --resolve "$DOMAIN:443:127.0.0.1" --max-time 5 -o /dev/null -w '%{http_code}' "https://$DOMAIN/") == 401 ]]; }
chrome() { docker exec agent-desktop grep -qx ready /run/desk-chrome.status 2>/dev/null; }
claude() { docker exec -u abc agent-desktop test -x /config/.local/bin/claude; }
private_ports() {
  [[ $(docker port agent-desktop | sort) == $'3000/tcp -> 127.0.0.1:3200\n3001/tcp -> 127.0.0.1:3201' ]]
}
check "Порты только на этом сервере" private_ports
check "Страница рабочего стола" wait_for local_page
check "Защищённая страница входа" wait_for https_page
check "Без входа стол закрыт" locked
check "Claude Code" claude
if wait_for chrome; then
  echo "OK  Google Chrome"
elif docker exec agent-desktop grep -qx installing /run/desk-chrome.status 2>/dev/null; then
  echo "Google Chrome ещё устанавливается. Проверьте статус позже."
else
  check "Google Chrome" chrome
fi
if ((failed)); then fail "Есть сбои. См. раздел «Если не работает» в README."; fi
current=$(docker image inspect --format '{{.Id}}' agent-desktop:local)
if [[ -n $previous && -n $current && $previous != "$current" ]]; then
  docker image rm "$previous" || echo "Предыдущий образ ещё используется."
fi

echo "Откройте /start в личном чате с ботом. Вход и картинку проверьте в Telegram."
