#!/usr/bin/env bash
# Check a running desktop: ./check.sh [--restart] [--update OLD_IMAGE] [--name CONTAINER] [--out FOLDER]
#
# Looks at processes, dock, browser, Claude Code, look, language, ports, who may open the
# stream, secrets, the three screen sizes and memory; saves screenshots. --restart also
# proves that a restart keeps what the client changed. --update makes a second desktop,
# CONTAINER-update, with a home folder of OLD_IMAGE, starts the image of CONTAINER on it twice,
# compares files and settings and removes that desktop with its volume. Meant for a test container: it opens
# and closes programs and resizes the screen, so close the desktop in your browser first.
# It never signs in anywhere.
# Exit code 0 means everything passed.
set -euo pipefail

# shellcheck source=/dev/null
source "$(dirname "${BASH_SOURCE[0]}")/check-lib.sh"

name="${DESK_NAME:-agent-desktop}"
out="./check-out"
restart=0
previous=""
while (($#)); do
  case "$1" in
    --name) name="$2"; shift 2 ;;
    --out) out="$2"; shift 2 ;;
    --restart) restart=1; shift ;;
    --update) previous="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
readonly DOCK=net.launchpad.plank.dock.settings:/net/launchpad/plank/docks/dock1/
readonly STATE=/config/.local/state/desk
readonly CHOICES=/config/.config/desk
readonly WALLPAPER=/backdrop/screen0/monitorscreen/workspace0/last-image
mkdir -p "${out}"

passed=0
failed=0
ok() { passed=$((passed + 1)); echo "  ok    $*"; }
bad() { failed=$((failed + 1)); echo "  FAIL  $*"; }
title() { printf '\n%s\n' "$*"; }
# expect "what is checked" "expected" "actual"
expect() { if [[ "$2" == "$3" ]]; then ok "$1: $3"; else bad "$1: expected «$2», got «$3»"; fi; }

as_user() { docker exec -u abc -e HOME=/config "${name}" "$@"; }
# A command inside the live desktop session; an error gives an empty answer.
desk() { as_user /usr/local/bin/desk-in-session "$@" 2>/dev/null || true; }
setting() { desk xfconf-query -c "$1" -p "$2"; }
running() { as_user pgrep -x "$1" >/dev/null 2>&1; }
mode() { as_user sed -n 's/.*"mode": "\([a-z-]*\)".*/\1/p' "${STATE}/layout.json" 2>/dev/null || true; }
CLAUDE_OWN=desk-agent.Desk-claude
claude_windows() { desk wmctrl -l -x | awk -v class="${CLAUDE_OWN}" '$3 == class' | wc -l | tr -d ' '; }

# wait_for SECONDS COMMAND...
wait_for() {
  local limit=$((SECONDS + $1))
  shift
  while ((SECONDS < limit)); do
    if "$@"; then return 0; fi
    sleep 1
  done
  return 1
}
desk_ready() { running plank && [[ -n "$(mode)" && "$(claude_windows)" == 1 ]]; }

shot() {
  if take_shot "${name}" "${out}/$1.png"; then
    ok "screenshot ${out}/$1.png"
  else
    bad "screenshot $1"
  fi
}

# The desktop of --update may belong to another run or to a person: it is never removed.
refuse_taken() {
  if docker container inspect "$1" >/dev/null 2>&1 || docker volume inspect "$1-home" >/dev/null 2>&1; then
    echo "$1 or its volume $1-home is there already: look at it and remove it" >&2
    exit 2
  fi
}
if [[ -n "${previous}" ]]; then
  # Said now and not after ten minutes of checks.
  if ! docker image inspect "${previous}" >/dev/null 2>&1; then
    echo "no image ${previous}" >&2
    exit 2
  fi
  refuse_taken "${name}-update"
fi

title "Start"
state="$(docker container inspect --format '{{.State.Status}}' "${name}" 2>/dev/null || echo none)"
if [[ "${state}" != running ]]; then
  echo "container ${name} is not running (${state})" >&2
  exit 1
fi
if wait_for 180 desk_ready; then
  # Honest only right after ./run.sh, so it is a figure, not a check.
  born="$(date -d "$(docker container inspect --format '{{.State.StartedAt}}' "${name}")" +%s 2>/dev/null || echo "")"
  ok "desktop, dock and Claude Code window are up${born:+, $(($(date +%s) - born)) s since container start}"
else
  bad "the desktop is not ready after 180 s"
fi

title "Processes"
for process in xfce4-session xfwm4 xfsettingsd xfce4-panel xfdesktop plank; do
  if running "${process}"; then ok "${process}"; else bad "${process} is not running"; fi
done
for program in desk_layout.py desk_corners.py; do
  if as_user pgrep -f "${program}" >/dev/null; then ok "${program}"; else bad "${program} is not running"; fi
done

title "Screen sizes"
bottom_strip() {
  desk xprop -root _NET_DESKTOP_GEOMETRY _NET_WORKAREA | tr -d ' ' |
    awk -F'[=,]' '/GEOMETRY/ { height = $3 } /WORKAREA/ { print height - $3 - $5 }'
}
# bounds WINDOW: "x y width height" with the frame, as they are on the screen.
bounds() { { desk xwininfo -id "$1"; desk xprop -id "$1" _NET_FRAME_EXTENTS; } | frame_bounds; }
claude_bounds() {
  bounds "$(desk wmctrl -l -x | awk -v class="${CLAUDE_OWN}" '$3 == class { print $1; exit }')"
}
# Every program window that does not fill the free area between the bar and the dock.
unfilled() {
  local id text area count=0
  area="$(desk xprop -root _NET_WORKAREA | sed 's/.*= //; s/,//g' | cut -d ' ' -f 1-4)"
  for id in $(desk wmctrl -l | awk '{ print $1 }'); do
    text="$(desk xprop -id "${id}" _NET_WM_WINDOW_TYPE WM_TRANSIENT_FOR)"
    [[ "${text}" == *TYPE_NORMAL* && "${text}" != *"WM_TRANSIENT_FOR(WINDOW)"* ]] || continue
    count=$((count + 1))
    misfit "${area}" "$(bounds "${id}")"
  done
  ((count)) || echo "no program window"
}
# "all round", the windows with square lower corners, or why nothing can be round.
square_corners() { desk /usr/bin/python3 /usr/local/lib/desk/desk_corners.py --check; }
# The dock on this screen: theme and width.
dock_look() { echo "$(desk gsettings get "${DOCK}" theme) $(desk gsettings get "${DOCK}" alignment)"; }
# Pixels of the Claude Code window that no letter can use: the padding on the left and on the right.
# A letter of JetBrains Mono 12 is 10 px wide.
terminal_air() {
  local line width columns
  # The shell inside the window: the terminal itself has the same name among its arguments.
  line="$(as_user pgrep -f '^bash .*desk-claude-shell' | head -n 1)"
  line="$(as_user ps -o tty= -p "${line:-0}" | tr -d ' ')"
  columns="$(as_user stty -F "/dev/${line}" size 2>/dev/null | cut -d ' ' -f 2)"
  width="$(desk wmctrl -l -x -G | awk -v class="${CLAUDE_OWN}" '$7 == class { print $5; exit }')"
  echo "$((${width:-0} - ${columns:-0} * 10))"
}
in_mode() { [[ "$(mode)" == "$1" ]]; }
resize() {
  local size="$1" want="$2" strip width="${1%x*}"
  desk selkies resize "${size}" >/dev/null
  if ! wait_for 20 in_mode "${want}"; then
    bad "${size}: layout «$(mode)», expected «${want}»"
    return
  fi
  sleep 5
  # Selkies makes X modes with a width divisible by 8: a 390 px phone gets 392.
  expect "${size} screen" "$(((width + 7) / 8 * 8)), ${size#*x}" "$(desk xprop -root _NET_DESKTOP_GEOMETRY | sed 's/.*= //')"
  strip="$(bottom_strip)"
  # More than that means the dock climbed up over its own strip.
  if ((${strip:-0} > 20 && ${strip:-0} < 130)); then
    ok "${size}: ${strip} px for the dock and the gap"
  else
    bad "${size}: ${strip:-?} px taken at the bottom"
  fi
  if [[ "${want}" != desktop ]]; then
    expect "${size}: windows that do not fill the free area" "" "$(unfilled)"
    expect "${size}: dock is a bar as wide as the screen" "'Desk-Bar' 'fill'" "$(dock_look)"
    expect "${size}: window frame" Desk-Light-Phone "$(setting xfwm4 /general/theme)"
    expect "${size}: wallpaper" /usr/share/backgrounds/desk/desk-phone.png \
      "$(setting xfce4-desktop "${WALLPAPER}")"
    case "$(setting thunar /last-side-pane)" in
      THUNAR_SIDEPANE_TYPE_HIDDEN*) ok "${size}: Files open without the side pane" ;;
      *) bad "${size}: Files open with the side pane" ;;
    esac
  fi
  if [[ "${want}" == phone-* ]]; then
    expect "${size}: names of the dock icons" false "$(desk gsettings get "${DOCK}" tooltips-enabled)"
  fi
  shot "stol-${size}"
}
# The size of the Settings window, e.g. 640x480; nothing if there is no window.
settings_window() {
  desk wmctrl -l -x -G | awk 'tolower($7) ~ /^xfce4-settings-manager/ { print $5 "x" $6; exit }'
}
settings_shown() { [[ -n "$(settings_window)" ]]; }
# The size of the text Settings was started with; nothing means the usual one.
# shellcheck disable=SC2016  # expanded inside the container
settings_text() {
  as_user bash -c 'tr "\0" "\n" <"/proc/$(pgrep -x xfce4-settings- | head -n 1)/environ" |
    sed -n "s/^GDK_DPI_SCALE=//p"' 2>/dev/null || true
}
close_settings() { as_user pkill xfce4-settings- >/dev/null 2>&1 || true; }
# open_settings SIZE: a fresh Settings window and its picture.
open_settings() {
  close_settings
  sleep 2
  docker exec -d -u abc -e HOME=/config "${name}" /usr/local/bin/desk-in-session xfce4-settings-manager
  if wait_for 30 settings_shown; then sleep 2; else bad "$1: no Settings window"; fi
  shot "nastrojki-$1"
}

# The phone lies on its side with the keyboard open: a strip is left for the windows.
open_keyboard() { desk selkies resize 904x230 >/dev/null; sleep 6; }

resize 1920x1080 desktop
resize 1440x900 desktop
before="$(claude_bounds)"
# The desktop starts with 1920x1080, then the client's laptop opens it: nothing may stay over the edge.
read -r x y wide high <<<"${before}"
if [[ -n "${high}" ]] && ((x >= 0 && y >= 0 && x + wide <= 1440 && y + high <= 900)); then
  ok "Claude Code window is inside a smaller computer screen: ${before}"
else
  bad "Claude Code window is cut off by a smaller computer screen: «${before}» on 1440x900"
fi
expect "lower corners of windows" "all round" "$(square_corners)"
air="$(terminal_air)"
if ((air >= 28 && air < 38)); then ok "padding of the terminal: ${air} px"; else bad "padding of the terminal: ${air} px, expected 28-37"; fi
pane="$(setting thunar /last-side-pane)"
names="$(desk gsettings get "${DOCK}" tooltips-enabled)"
resize 390x844 phone-portrait
resize 844x390 phone-landscape
# No window may keep the size of the strip: the keyboard is closed, then the owner's case, the
# phone is turned upright with the keyboard still open.
open_keyboard
resize 904x430 phone-landscape
open_keyboard
resize 592x850 phone-portrait
open_settings 592x850
expect "text of Settings on a phone" 1.35 "$(settings_text)"
resize 820x1000 narrow
resize 1440x900 desktop
expect "window frame on a computer" Desk-Light "$(setting xfwm4 /general/theme)"
expect "side pane of Files as before the phone" "${pane}" "$(setting thunar /last-side-pane)"
expect "names of the dock icons on a computer" "${names}" "$(desk gsettings get "${DOCK}" tooltips-enabled)"
expect "dock on a computer" "'Desk' 'center'" "$(dock_look)"
expect "Claude Code window as before the phone" "${before:-known bounds}" "$(claude_bounds)"
expect "lower corners of windows after the phone" "all round" "$(square_corners)"
open_settings 1440x900
expect "text of Settings on a computer" "" "$(settings_text)"
size="$(settings_window)"
if [[ -n "${size}" ]] && ((${size#*x} <= 540)); then
  ok "Settings on a computer: ${size}"
else
  bad "Settings on a computer: «${size}», expected no higher than 540"
fi
close_settings
expect "Claude Code windows after the resizes" 1 "$(claude_windows)"
left="$(desk wmctrl -l -x -G | awk -v class="${CLAUDE_OWN}" '$7 == class { print $3; exit }')"
if ((${left:-0} > 4)); then ok "window is not glued to the left edge: x=${left}"; else bad "window is glued to the left edge: x=${left:-?}"; fi

title "Dock"
expect "items" \
  "['files.dockitem', 'browser.dockitem', 'claude.dockitem', 'settings.dockitem']" \
  "$(desk gsettings get "${DOCK}" dock-items)"
expect "gap under the dock" true "$(setting xfce4-panel /panels/panel-2/enable-struts)"

title "Browser"
chrome_known() { [[ "$(as_user cat /run/desk-chrome.status 2>/dev/null)" =~ ^(ready|failed)$ ]]; }
wait_for 420 chrome_known || true
expect "Google Chrome" ready "$(as_user cat /run/desk-chrome.status 2>/dev/null || true)"
echo "        $(as_user /opt/google/chrome/google-chrome --version 2>/dev/null || echo "no version")"
for scheme in http https; do
  expect "default for ${scheme}" google-chrome.desktop "$(desk xdg-mime query default "x-scheme-handler/${scheme}")"
done

# The way of `claude auth login`: the plain program of Chrome, and no Chrome running yet.
chrome_window() { desk wmctrl -lx | grep -qi 'google-chrome\.'; }
as_user pkill -f /opt/google/chrome/chrome || true
sleep 2
desk bash -c 'setsid nohup google-chrome-stable about:blank >/dev/null 2>&1 &' || true
if wait_for 20 chrome_window; then ok "a link opens Chrome when it is closed"; else bad "a link does not open Chrome when it is closed"; fi
as_user pkill -f /opt/google/chrome/chrome || true
expect "lowest video rate" 4000,1500-20000 "$(as_user printenv SELKIES_VIDEO_BITRATE)"

title "Claude Code"
version="$(as_user /config/.local/bin/claude --version 2>/dev/null || true)"
if [[ "${version}" =~ [0-9]+\.[0-9]+\.[0-9]+ ]]; then ok "version ${version}"; else bad "no version: «${version}»"; fi
if as_user bash -ic 'command -v claude' >/dev/null 2>&1; then
  ok "«claude» works in a plain terminal"
else
  bad "«claude» is not found in a plain terminal"
fi
desk /usr/local/bin/desk-claude >/dev/null
desk /usr/local/bin/desk-claude >/dev/null
sleep 3
expect "windows after two more starts" 1 "$(claude_windows)"

title "Documents, sound and video, Node.js"
version="$(as_user node --version 2>/dev/null || true)"
if [[ "${version}" == v22.* ]]; then ok "Node.js ${version}"; else bad "Node.js 22 expected, got «${version}»"; fi
version="$(as_user npm --version 2>/dev/null || true)"
if [[ "${version}" =~ ^[0-9]+\. ]]; then ok "npm ${version}"; else bad "no npm: «${version}»"; fi
# Programs from npm must outlive an update of the machine, so they belong into the home folder.
expect "npm installs into" /config/.local "$(as_user npm config get prefix 2>/dev/null || true)"
# shellcheck disable=SC2016  # expanded by the shell in the container, here and below
if as_user sh -c 'cd "$(mktemp -d)" && ffmpeg -v error -f lavfi -i sine=d=1 -f lavfi -i testsrc=d=1 \
  -c:v libx264 -c:a aac out.mp4 && ffprobe -v error out.mp4 && ffmpeg -v error -i out.mp4 out.mp3 && test -s out.mp3' 2>/dev/null; then
  ok "ffmpeg makes MP4 and MP3"
else
  bad "ffmpeg does not make MP4 and MP3"
fi
# Each program of LibreOffice opens a file and writes the format of Microsoft and a PDF. The home
# of LibreOffice is a folder of its own here: the check leaves nothing in the person's settings.
office_makes() { # SOURCE, its content on stdin, FORMAT…
  # shellcheck disable=SC2016
  docker exec -i -u abc -e HOME=/config "${name}" sh -c 'cd "$(mktemp -d)" && cat >"$1" && source="$1" && shift && for format; do
    timeout 120 soffice -env:UserInstallation="file://${PWD}/home" --headless --convert-to "${format}" "${source}" \
      >/dev/null 2>&1 && test -s "${source%.*}.${format}" || exit 1; done' office "$@"
}
office() { # NAME SOURCE CONTENT FORMAT…
  if printf '%s' "$3" | office_makes "$2" "${@:4}"; then ok "$1: ${*:4}"; else bad "$1 does not make ${*:4}"; fi
}
office Writer check.txt 'Счёт на муку' docx pdf
office Calc check.csv $'имя,сумма\nМука,120\n' xlsx pdf
ns=urn:oasis:names:tc:opendocument:xmlns
office Impress check.fodp "<?xml version=\"1.0\" encoding=\"UTF-8\"?><office:document xmlns:office=\"${ns}:office:1.0\" \
xmlns:draw=\"${ns}:drawing:1.0\" office:version=\"1.3\" \
office:mimetype=\"application/vnd.oasis.opendocument.presentation\"><office:body><office:presentation>\
<draw:page draw:name=\"1\"/></office:presentation></office:body></office:document>" pptx pdf

title "Look"
expect "controls" Desk-Light "$(setting xsettings /Net/ThemeName)"
expect "window frames" Desk-Light "$(setting xfwm4 /general/theme)"
expect "icons" Desk "$(setting xsettings /Net/IconThemeName)"
expect "cursor" WhiteSur-cursors "$(setting xsettings /Gtk/CursorThemeName)"
expect "dock theme" "'Desk'" "$(desk gsettings get "${DOCK}" theme)"
expect "wallpaper" /usr/share/backgrounds/desk/desk-light.png \
  "$(setting xfce4-desktop "${WALLPAPER}")"
expect "files with Apple marks" 0 "$(as_user find /usr/share/icons/Desk /usr/share/icons/MacTahoe \
  /usr/share/icons/MacTahoe-light /usr/share/backgrounds /usr/share/themes/Desk-Light \
  \( -name '*start-here*' -o -name '*folder-apple*' -o -iname '*tahoe*.jp*g' \) -print | wc -l | tr -d ' ')"

# The same function runs inside the container. Our own changelog of colours lives in
# desk_home.py and is not searched.
expect "files with the old yellow look" "" "$(as_user bash -c "$(declare -p OLD_COLOURS); $(declare -f old_look); old_look \"\$@\"" sh \
  /usr/share/icons/Desk /usr/share/pixmaps/desk.svg /usr/share/plank/themes/Desk /defaults/xfce \
  /usr/share/doc/agent-desktop/wallpaper.svg /usr/share/doc/agent-desktop/wallpaper-phone.svg /config/.config/xfce4/xfconf/xfce-perchannel-xml)"
for icon in /usr/share/pixmaps/desk.svg /usr/share/icons/Desk/apps/scalable/desk-agent.svg; do
  expect "${icon##*/} is ours" "same" "$(docker exec "${name}" cat "${icon}" 2>/dev/null |
    cmp -s - "$(dirname "${BASH_SOURCE[0]}")/assets/icons/${icon##*/}" && echo same || echo other)"
done
expect "pages of Settings a beginner does not need" "" "$(as_user bash -c \
  "$(declare -p BEGINNER_PAGES); $(declare -f extra_pages); extra_pages /usr/share/applications")"
# shellcheck disable=SC2016  # expanded inside the container
expect "pages of Settings with a foreign icon" "" "$(as_user bash -c '
  for file in $(grep -l "X-XFCE-SettingsDialog" /usr/share/applications/*.desktop); do
    grep -qE "^(NoDisplay|Hidden)=true" "${file}" && continue
    icon="$(sed -n "s/^Icon=//p" "${file}" | head -n 1)"
    [[ -e "/usr/share/icons/Desk/apps/scalable/${icon}.svg" ]] || echo "${file##*/}: ${icon}"
  done')"

title "Language"
# speaks LANGUAGE LOCALE THURSDAY: what the session was started with and what the app is told.
speaks() {
  expect "locale of the session" "$2" "$(desk printenv LC_ALL)"
  expect "language of the menus" "${2%%.*}:$1" "$(desk printenv LANGUAGE)"
  expect "name of a day" "$3" "$(desk date -d 2026-01-01 +%A)"
  expect "language for the app" "$1" "$(as_user cat /run/desk-language 2>/dev/null || true)"
}
speaks en en_US.UTF-8 Thursday
expect "locales to choose from" "en_US.utf8 ru_RU.utf8" \
  "$(as_user locale -a | grep -xE '(en_US|ru_RU)\.utf8' | sort | paste -s -d ' ' -)"
expect "difference from UTC" +0300 "$(desk date +%z)"

title "Closed to the outside"
network="$(docker container inspect --format '{{.HostConfig.NetworkMode}}' "${name}")"
expect "ways in past 127.0.0.1" "" "$(docker port "${name}" | open_ports "${network}")"

title "Who may open the stream"
# Asked from inside the container: a page open in the desktop's own browser comes this way.
readonly STREAM=http://127.0.0.1:3000/api/websockets
origin="$(docker container inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${name}" |
  sed -n 's/^SELKIES_ALLOWED_ORIGINS=//p')"
if [[ "${origin}" =~ ^https?://[^/*,[:space:]]+$ ]]; then
  ok "one allowed origin: ${origin}"
else
  bad "allowed origin is «${origin}»"
fi
# 101 first: without it a 403 could come from a wrong address and prove nothing.
expect "allowed origin" 101 "$(stream_status "${STREAM}" "${origin}" docker exec "${name}")"
for foreign in https://evil.example null; do
  expect "foreign origin ${foreign}" 403 "$(stream_status "${STREAM}" "${foreign}" docker exec "${name}")"
done

title "Nothing personal in the image"
image="$(docker container inspect --format '{{.Image}}' "${name}")"
found="$(docker run --rm --network none --entrypoint /bin/sh "${image}" -c "${PERSONAL_SEARCH}")"
expect "accounts, keys, sessions" "" "${found}"
expect "secrets in variables" "" "$(docker image inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "${image}" |
  sed 's/=.*//' | grep -iE 'token|secret|passw|api_?key' || true)"

title "Home folder"
expect "files of root in the home folder" "" "$(docker exec "${name}" find /config -user root | head -n 3)"

title "All programs open"
# The kernel keeps only 15 letters of a process name.
close_programs() {
  local program
  for program in thunar-real mousepad xfce4-settings- chrome; do
    as_user pkill "${program}" >/dev/null 2>&1 || true
  done
}
window_shown() { desk wmctrl -l -x | has_window "$1"; }
window_gone() { ! window_shown "$1"; }
readonly CLASSES=(thunar mousepad xfce4-settings-manager google-chrome)
close_programs
for class in "${CLASSES[@]}"; do
  # A window left from before would pass for a new one.
  wait_for 10 window_gone "${class}" || bad "a ${class} window was open before this check"
done
for program in "/usr/local/bin/desk-files" "mousepad" "xfce4-settings-manager" "/usr/local/bin/desk-browser about:blank"; do
  read -r -a words <<<"${program}"
  docker exec -d -u abc -e HOME=/config "${name}" /usr/local/bin/desk-in-session "${words[@]}"
done
for class in "${CLASSES[@]}"; do
  if wait_for 60 window_shown "${class}"; then ok "window of ${class}"; else bad "no window of ${class}"; fi
done
sleep 5
# Plank calls an icon without a launcher of its own "transient". The editor has no place in the dock
# (the owner, 26.12.2026), so its open window is the only one allowed here.
expect "extra dock icons" "(['file:///usr/share/applications/org.xfce.mousepad.desktop'],)" "$(desk gdbus call --session --dest net.launchpad.plank \
  --object-path /net/launchpad/plank/dock1 --method net.launchpad.plank.Items.GetTransientApplications)"
shot "stol-1440x900-okna"
echo "        memory: $(docker stats --no-stream --format '{{.MemUsage}}' "${name}")"
close_programs

# Expects the home folder of a new machine, as the rest of this check does.
title "Files"
files_title() { desk wmctrl -l -x | window_title thunar-real.Thunar-real; }
files_shown() { [[ -n "$(files_title)" ]]; }
wait_for 10 window_gone thunar || bad "a thunar window stayed open"
# The way of the dock and the menu: the launcher, with no folder named.
docker exec -d -u abc -e HOME=/config "${name}" /usr/local/bin/desk-in-session \
  gio launch /usr/share/applications/thunar.desktop
wait_for 30 files_shown || true
sleep 2
expect "title of the window from the launcher" "Рабочая папка" "$(files_title)"
expect "extra dock icons with Files open" "(@as [],)" "$(desk gdbus call --session --dest net.launchpad.plank \
  --object-path /net/launchpad/plank/dock1 --method net.launchpad.plank.Items.GetTransientApplications)"
shot "fajly"
expect "style of the window title" THUNAR_WINDOW_TITLE_STYLE_FOLDER_NAME_WITHOUT_THUNAR_SUFFIX \
  "$(setting thunar /misc-window-title-style)"
expect "path in Files" ThunarLocationButtons "$(setting thunar /last-location-bar)"
expect "width of the side pane" 200 "$(setting thunar /last-separator-position)"
expect "home entry hidden in the side pane" file:///config \
  "$(setting thunar /hidden-bookmarks | grep -x file:///config || true)"
expect "first bookmark" "Рабочая папка" \
  "$(as_user head -n 1 /config/.config/gtk-3.0/bookmarks 2>/dev/null | cut -d ' ' -f 2- || true)"
expect "desktop folder" "/config/Рабочий стол" "$(desk xdg-user-dir DESKTOP)"
expect "technical folders in sight" "" "$(as_user bash -c "$(declare -f unknown_folders); unknown_folders /config")"
# The home folder itself: the side pane and the folders are for the eye.
docker exec -d -u abc -e HOME=/config "${name}" /usr/local/bin/desk-in-session /usr/local/bin/desk-files /config
sleep 3
shot "fajly-dom"
close_programs
expect "folder icons with a sign of Apple" "" "$(as_user bash -c \
  "$(declare -f marked_folders); marked_folders /usr/share/icons/MacTahoe /usr/share/icons/MacTahoe-light")"

title "Top bar with no window"
# bamf OBJECT METHOD [ARGUMENT]: the single string of the answer.
bamf() {
  local object="$1" method="$2"
  shift 2
  desk gdbus call --session --dest org.ayatana.bamf --object-path "${object}" --method "org.ayatana.bamf.${method}" "$@" |
    sed "s/^('//; s/',)$//"
}
# The name BAMF has for the desktop. With no window in front there is no active program for it
# (ActiveApplication returns nothing), the active window is the desktop.
desktop_name() {
  local view
  view="$(bamf /org/ayatana/bamf/matcher matcher.ActiveApplication)"
  [[ "${view}" == /* ]] || view="$(bamf /org/ayatana/bamf/matcher matcher.ActiveWindow)"
  [[ "${view}" != /* ]] || bamf "${view}" view.Name
}
desktop_named() { [[ -n "$(desktop_name)" ]]; }
# What a person sees is decided by the pictures: with Claude Code in front and with nothing.
desk /usr/local/bin/desk-claude >/dev/null
sleep 2
shot "stol-okno-vperedi"
desk wmctrl -k on >/dev/null
sleep 2
shot "stol-bez-okon"
expect "name in the top bar" "a new name" \
  "$("$(dirname "${BASH_SOURCE[0]}")/check-bar.py" "${out}/stol-bez-okon.png" "${out}/stol-okno-vperedi.png" 2>&1 || true)"
# The picture tells that a new name is there, BAMF which one. No name is a failure too.
wait_for 20 desktop_named || true
expect "name of the desktop" "Desktop" "$(desktop_name)"
desk wmctrl -k off >/dev/null

client_files() { as_user bash -c "$(declare -f person_files); person_files /config ${1:-}"; }

if ((restart)); then
  title "Restart"
  desk gsettings set "${DOCK}" icon-size 54 >/dev/null
  desk xfconf-query -c xfce4-terminal -p /font-name -s "JetBrains Mono 13" >/dev/null
  # A new file under a free name: the person may have a check.txt.
  note="$(as_user mktemp "/config/Рабочая папка/check.XXXXXXXXXX")"
  # shellcheck disable=SC2016  # expanded inside the container
  as_user bash -c 'echo "text of the client" >"$1"' bash "${note}"
  # Read the saved desktop preferences.
  # shellcheck disable=SC2016  # expanded inside the container
  as_user bash -c 'mkdir -p "$1" && echo ru >"$1/language" && echo Etc/GMT-5 >"$1/timezone"' bash "${CHOICES}"
  sleep 3
  files="$(client_files whole)"
  docker restart "${name}" >/dev/null
  sleep 5
  if wait_for 180 desk_ready; then ok "the desktop is back"; else bad "no desktop 180 s after the restart"; fi
  expect "dock size of the client" 54 "$(desk gsettings get "${DOCK}" icon-size)"
  expect "terminal font of the client" "JetBrains Mono 13" "$(setting xfce4-terminal /font-name)"
  expect "text in the file of the client" "text of the client" "$(as_user cat "${note}" 2>/dev/null || true)"
  expect "files changed by the restart" "" "$(diff <(echo "${files}") <(client_files whole) || true)"
  expect "Claude Code windows" 1 "$(claude_windows)"
  speaks ru ru_RU.UTF-8 четверг
  expect "difference from UTC as chosen" +0500 "$(desk date +%z)"
  expect "desktop folder in another language" "/config/Рабочий стол" "$(desk xdg-user-dir DESKTOP)"
  shot "stol-restart"
  # The next start is in English again, by the clock of the container.
  as_user rm -f "${CHOICES}/language" "${CHOICES}/timezone"
  desk gsettings reset "${DOCK}" icon-size >/dev/null
  desk xfconf-query -c xfce4-terminal -p /font-name -s "JetBrains Mono 12" >/dev/null
  as_user rm -f "${note}"
fi

if [[ -n "${previous}" ]]; then
  title "Update of a home folder of ${previous}"
  # From here on every helper talks to the second desktop.
  name="${name}-update"
  drop_update() {
    docker rm -f "${name}" >/dev/null 2>&1 || true
    docker volume rm "${name}-home" >/dev/null 2>&1 || true
  }
  start_update() {
    DESK_IMAGE="$1" DESK_NAME="${name}" DESK_VOLUME="${name}-home" DESK_PORT="${DESK_UPDATE_PORT:-3290}" \
      DESK_ORIGIN="" "$(dirname "${BASH_SOURCE[0]}")/run.sh" >/dev/null
  }
  # The same wide screen every time: a narrow one has other values.
  settled() {
    if ! wait_for 180 desk_ready; then bad "$1: no desktop after 180 s"; fi
    desk selkies resize 1440x900 >/dev/null
    wait_for 20 in_mode desktop || bad "$1: layout «$(mode)», expected «desktop»"
    sleep 6
  }
  # Every value of the settings, one on a line. "xfconf-query -lv" does not show what is in an array,
  # so each value is asked for by its name; the parts of an array are joined by tabs.
  client_settings() {
    local channel
    for channel in xfce4-panel xfce4-terminal xfce4-desktop xfwm4 xsettings thunar xfce4-settings-manager; do
      # shellcheck disable=SC2016  # expanded inside the container
      desk bash -c 'xfconf-query -c "$1" -l | while IFS= read -r property; do
        printf "%s %s %s\n" "$1" "${property}" "$(xfconf-query -c "$1" -p "${property}" </dev/null | paste -s -)"
      done' bash "${channel}"
    done
    desk dconf dump /net/launchpad/plank/ | sed 's/^/plank /'
  }
  # XFCE reads and writes numbers in the language of the session: a comma would spoil them.
  opacity() {
    desk env LC_ALL=C xfconf-query -c xfce4-panel -p /panels/panel-1/background-rgba | tail -n 1 | sed 's/0*$//'
  }
  set_opacity() {
    desk env LC_ALL=C xfconf-query -c xfce4-panel -p /panels/panel-1/background-rgba -n -a \
      -t double -s 1 -t double -s 1 -t double -s 1 -t double -s "$1" >/dev/null
  }

  if [[ "$(docker image inspect --format '{{.Id}}' "${previous}")" == "${image}" ]]; then
    bad "${previous} is the image that is being checked, not the previous one"
  fi
  refuse_taken "${name}"
  # Docker gives the name to one run only. What a failed start leaves may be the desktop of another
  # run, so it is removed at the end only if this start has succeeded.
  if ! start_update "${previous}"; then
    echo "${name} has not started; if it or its volume ${name}-home is there, look at it and remove it" >&2
    exit 1
  fi
  trap drop_update EXIT
  settled "the previous image"
  # due MARK: 1 if the update still has to do this step, 0 if the previous image has done it. What
  # the client has removed since then does not come back.
  due() { if as_user test -e "${STATE}/$1"; then echo 0; else echo 1; fi; }
  lines="$(due terminal-air) $(due files-view)"
  new_opacity="$(due panel-opacity)"
  # shellcheck disable=SC2016  # expanded inside the container
  as_user bash -c '
    set -e
    mkdir -p ~/Desktop ~/.config/gtk-3.0
    echo "text of the client" >"$(mktemp ~/"Рабочая папка/check.XXXXXXXXXX")"
    echo plan >~/Desktop/plan.txt
    cd ~/.config/gtk-3.0
    echo "vte-terminal { font-weight: 400; }" >gtk.css
    chmod 600 gtk.css
    echo "file:///srv Own" >bookmarks
    echo precious | tee gtk.css.desk >bookmarks.desk'
  desk gsettings set "${DOCK}" icon-size 54 >/dev/null
  desk xfconf-query -c xfce4-terminal -p /font-name -n -t string -s "JetBrains Mono 13" >/dev/null
  desk xfconf-query -c xfce4-terminal -p /color-background -n -t string -s "#123456" >/dev/null
  desk xfconf-query -c xfce4-settings-manager -p /last/window-width -n -t int -s 580 >/dev/null
  desk xfconf-query -c xfce4-settings-manager -p /last/window-height -n -t int -s 640 >/dev/null
  set_opacity 0.78
  sleep 6
  files="$(client_files)"
  settings="$(client_settings)"
  expect "opacity of the old top bar" 0.78 "$(opacity)"
  expect "noted before the update" "" "$(lost_lines "xfce4-settings-manager /last/window-width 580
xfce4-settings-manager /last/window-height 640
xfce4-terminal /font-name JetBrains Mono 13
xfce4-terminal /color-background #123456
plank icon-size=54" "${settings}")"

  docker stop "${name}" >/dev/null
  docker rm "${name}" >/dev/null
  start_update "${image}"
  settled "first start of the new image"
  expect "files of the client changed by the update" "" "$(diff <(echo "${files}") <(client_files) || true)"
  if ((new_opacity)); then
    # The one value that the update has to change is looked at by itself.
    settings="$(grep -v '^xfce4-panel /panels/panel-1/background-rgba ' <<<"${settings}")"
    expect "opacity nobody has changed" 0.55 "$(opacity)"
  else
    expect "opacity after an image that has done this step" 0.78 "$(opacity)"
  fi
  expect "settings of the client lost by the update" "" "$(lost_lines "${settings}" "$(client_settings)")"
  # shellcheck disable=SC2016  # expanded inside the container
  expect "our line in gtk.css and in the bookmarks" "${lines}" "$(as_user bash -c 'cd ~/.config/gtk-3.0
    echo "$(grep -c /desk/terminal.css gtk.css) $(grep -c " Рабочая папка$" bookmarks)"' || true)"

  # The client goes back to the old opacity: the second start must not touch it.
  set_opacity 0.78
  sleep 6
  files="$(client_files whole)"
  settings="$(client_settings)"
  docker restart "${name}" >/dev/null
  sleep 5
  settled "second start of the new image"
  expect "files changed by the second start" "" "$(diff <(echo "${files}") <(client_files whole) || true)"
  expect "settings lost by the second start" "" "$(lost_lines "${settings}" "$(client_settings)")"
  expect "opacity the client has chosen" 0.78 "$(opacity)"
  expect "unfinished copies" "" "$(as_user find /config -name '*.desk-*' -print)"
  expect "files of root in the home folder" "" "$(docker exec "${name}" find /config -user root | head -n 3)"
  open_settings obnovlenie
  expect "size of Settings the client has chosen" "580 640" \
    "$(setting xfce4-settings-manager /last/window-width) $(setting xfce4-settings-manager /last/window-height)"
  close_settings
  shot "stol-obnovlenie"
else
  printf '\nNot checked: the update of a home folder. Name the previous image: --update OLD_IMAGE\n'
fi

printf '\n%s passed, %s failed. Look at the screenshots in %s yourself.\n' "${passed}" "${failed}" "${out}"
((failed == 0))
