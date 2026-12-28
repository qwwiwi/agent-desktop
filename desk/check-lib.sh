# shellcheck shell=bash
# The parts of check.sh that decide "good" or "bad". They live apart so that
# tests/test_check.py can feed them bad input without Docker.

# open_ports NETWORK_MODE <"docker port" output
# Prints every reason why the desktop may be reachable from outside; nothing means closed.
open_ports() {
  awk -v network="$1" '
    NF { seen++; if ($3 !~ /^127\.0\.0\.1:[0-9]+$/) print $1 " listens on " $3 }
    END {
      if (!seen) print "no published port"
      if (network == "host" || network == "") print "network mode: " (network == "" ? "unknown" : network)
    }'
}

# stream_status URL ORIGIN COMMAND...
# Prints the HTTP status the stream gives to a page of ORIGIN: 101 lets it in, 403 refuses,
# 000 means no answer. COMMAND starts curl in the right place, e.g. docker exec NAME.
stream_status() {
  local url="$1" origin="$2"
  shift 2
  # After 101 the connection stays open, so curl always ends by the time limit here.
  "$@" curl -s -o /dev/null -w '%{http_code}' --http1.1 --noproxy '*' --max-time "${STREAM_WAIT:-5}" \
    -H 'Connection: Upgrade' -H 'Upgrade: websocket' -H 'Sec-WebSocket-Version: 13' \
    -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' -H "Origin: ${origin}" "${url}" || true
}

# has_window CLASS <"wmctrl -l -x" output
# Looks at the class only: the title of another window may hold the same word.
has_window() {
  awk -v class="$1" 'index(tolower($3), class) { found = 1 } END { exit !found }'
}

# frame_bounds <"xwininfo -id" and "xprop -id ... _NET_FRAME_EXTENTS" output
# Prints "x y width height" of the window together with its frame; nothing if they are unknown.
frame_bounds() {
  awk '
    /Absolute upper-left X:/ { x = $NF }
    /Absolute upper-left Y:/ { y = $NF }
    $1 == "Width:" { width = $2 }
    $1 == "Height:" { height = $2 }
    /^_NET_FRAME_EXTENTS.*=/ { sub(/.*=/, ""); split($0, side, ",") }
    END {
      if (width && height) print x - side[1], y - side[3], width + side[1] + side[2], height + side[3] + side[4]
    }'
}

# misfit "FREE AREA" "BOUNDS", both "x y width height": says what is wrong unless the window fills
# the area. The flags of a maximised window are no proof: they survive a change of the screen.
# A terminal ends up to one line short; larger than the area is never good.
misfit() {
  awk -v area="$1" -v bounds="$2" '
    function far(gap, most) { return gap < -4 || gap > most }
    BEGIN {
      if (split(area, a, " ") != 4 || split(bounds, b, " ") != 4) bad = 1
      else bad = far(b[1] - a[1], 4) || far(b[2] - a[2], 4) || far(a[3] - b[3], 24) || far(a[4] - b[4], 24)
      if (bad) print "«" bounds "» in «" area "»"
    }'
}

# Colours of the look before 2026-12-26: the yellow and its shades, the green hills, the orange
# pencil and badge, the teal folder.
readonly OLD_COLOURS='#(f5be1b|ffd45c|f9d977|f7cd55|e9b93a|f7efdc|eadfc6|bcd0ca|a9c3bd|e2713d|2f7d78|46a39c)|226;;113;;61'

# old_look PATH...: prints every file that still has a colour of the old look. A path that does
# not exist is reported too: a check of nothing must not pass.
old_look() {
  local path
  for path in "$@"; do
    [[ -e "${path}" ]] || echo "missing: ${path}"
  done
  grep -rliE "${OLD_COLOURS}" "$@" 2>/dev/null || true
}

# marked_folders THEME...: prints every folder icon with a sign of Apple that is still there,
# that is, one of the names of plain_folders in build/finish.sh that is not the plain folder.
marked_folders() {
  local theme icon plain
  for theme in "$@"; do
    if [[ ! -d "${theme}" ]]; then
      echo "missing: ${theme}"
      continue
    fi
    find "${theme}" -path '*/places/*' ! -type d \( -name '*template*' -o -name '*applications*' \
      -o -name '*appstore*' -o -name '*app-store*' -o -name '*finder*' \) -print |
      while IFS= read -r icon; do
        plain="${icon%/*}/folder.svg"
        [[ "${icon}" != *-symbolic.svg ]] || plain="${icon%/*}/folder-symbolic.svg"
        cmp -s "${icon}" "${plain}" || echo "${icon}"
      done
  done
}

# unknown_folders HOME: prints the folders a person sees in the home folder that are neither
# named by XDG nor the work folder, so most likely technical ones of the image.
unknown_folders() {
  local path name
  for path in "$1"/*/; do
    [[ -d "${path}" ]] || continue
    name="$(basename "${path}")"
    [[ "${name}" != "Рабочая папка" ]] || continue
    if grep -qxF "${name}" "$1/.hidden" 2>/dev/null; then continue; fi
    if grep -qF "\"\$HOME/${name}\"" "$1/.config/user-dirs.dirs" 2>/dev/null; then continue; fi
    echo "${name}"
  done
}

# person_files HOME [whole]: prints name, rights and checksum of every file of the client: those a
# person sees in the home folder and the files beside which an update writes. The lines that an
# update adds are left out, so the list before an update and the one after it must be the same.
# "whole" leaves nothing out: for two starts of the same image.
person_files() {
  local home="$1" whole="${2:-}" path
  local ours='^(@import url\("/usr/local/lib/desk/terminal\.css"\);|file://[^ ]* Рабочая папка)$'
  {
    find "${home}" -mindepth 1 \( -path "${home}/.*" -o -path "${home}/ssl" \) -prune -o ! -type d -print
    find "${home}/.config/gtk-3.0" "${home}/.config/user-dirs.dirs" ! -type d -print 2>/dev/null || true
  } | LC_ALL=C sort | while IFS= read -r path; do
    # shellcheck disable=SC2012  # only the rights are taken, not the name
    printf '%s %s ' "${path#"${home}/"}" "$(ls -ld "${path}" | cut -c 1-10)"
    if [[ -L "${path}" ]]; then
      readlink "${path}"
    elif [[ ! -f "${path}" ]]; then
      # Reading a pipe would never end.
      echo "not a file"
    elif [[ -n "${whole}" ]]; then
      cksum <"${path}"
    else
      { LC_ALL=C grep -avE "${ours}" "${path}" || true; } | cksum
    fi
  done
}

# lost_lines BEFORE AFTER: prints every line of BEFORE that is not in AFTER. An empty BEFORE is
# reported too: a comparison with nothing must not pass.
lost_lines() {
  if [[ -z "$1" ]]; then
    echo "nothing was noted before"
    return
  fi
  grep -vxF -f <(printf '%s\n' "$2") <<<"$1" || true
}

# window_title CLASS <"wmctrl -l -x" output
# Prints the title of the first window of this class.
window_title() {
  awk -v class="$1" '$3 == class { $1 = $2 = $3 = $4 = ""; sub(/^ +/, ""); print; exit }'
}

# The pages of Settings that a beginner needs; pavucontrol has two names, old and new.
readonly BEGINNER_PAGES=" xfce-ui-settings xfce4-notifyd-config xfce-backdrop-settings \
org.pulseaudio.pavucontrol pavucontrol xfce-display-settings xfce-keyboard-settings \
xfce-mouse-settings xfce4-mime-settings xfce4-accessibility-settings "

# extra_pages FOLDER: prints the launchers that Settings shows besides BEGINNER_PAGES.
extra_pages() {
  local file page
  for file in "$1"/*.desktop; do
    grep -q 'X-XFCE-SettingsDialog' "${file}" || continue
    if grep -qE '^(NoDisplay|Hidden)=true' "${file}"; then continue; fi
    page="$(basename "${file}" .desktop)"
    if [[ "${BEGINNER_PAGES}" != *" ${page} "* ]]; then echo "${page}"; fi
  done
}

# take_shot CONTAINER FILE: fails if there is no new picture, never leaves an old one.
take_shot() {
  local inside="${SHOT_FILE:-/tmp/desk-check.png}"
  rm -f "$2"
  docker exec "$1" rm -f "${inside}" || return 1
  docker exec -u abc -e HOME=/config "$1" /usr/local/bin/desk-in-session scrot "${inside}" \
    >/dev/null 2>&1 || return 1
  docker cp "$1:${inside}" "$2" >/dev/null 2>&1 || return 1
  [[ -s "$2" ]]
}

# Runs inside the image: sh -c "${PERSONAL_SEARCH}" sh [ROOT]. Prints files with accounts and
# keys. No -xdev: /config is a volume and would be skipped. The shared "snakeoil" test key of
# the ssl-cert package comes with the base image and lies outside the folders searched for
# keys; Selkies makes its own certificate in /config for every machine.
# shellcheck disable=SC2016,SC2034  # expanded inside the image; used by check.sh
readonly PERSONAL_SEARCH='
  root="${1:-}"
  find "${root:-/}" \( -path "${root}/proc" -o -path "${root}/sys" -o -path "${root}/dev" \) -prune \
    -o -type f \( \
    -name .credentials.json -o -name .claude.json -o -name .netrc -o -name .git-credentials \
    -o -name .env -o -name "id_rsa*" -o -name "id_ed25519*" -o -name "authorized_keys*" \
    -o -name .bash_history -o -name "Login Data" \) -print
  for folder in config defaults custom-cont-init.d etc/s6-overlay root home usr/local; do
    grep -rlIE "sk-ant-[a-zA-Z0-9]|ghp_[a-zA-Z0-9]{30}|BEGIN ([A-Z0-9]+ )*PRIVATE KEY" \
      "${root}/${folder}" 2>/dev/null
  done
  true'
