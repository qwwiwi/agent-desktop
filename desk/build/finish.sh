#!/usr/bin/env bash
# Last steps inside the image. "prepare" runs before our files are copied, "complete" after.
set -euo pipefail

readonly APPS=/usr/share/applications

log() { echo "[finish] $*"; }

prepare() {
  # Chrome is installed later on the client's machine and brings its own launchers. Ours
  # keep their place, so the dock and the menu have one Chrome.
  local name
  for name in google-chrome com.google.Chrome; do
    dpkg-divert --local --no-rename --divert "${APPS}/${name}.desktop.dist" --add "${APPS}/${name}.desktop"
  done
}

# The pages of Settings: our own icon for each launcher. The name of the icon is
# read from the launcher itself, so a renamed icon in a new XFCE does not bring a foreign one back.
readonly SETTINGS_ICONS=(
  xfce-ui-settings:appearance
  xfce-wm-settings:windows
  xfce-wmtweaks-settings:windows-more
  xfce4-notifyd-config:notifications
  panel-preferences:panel
  xfce-workspaces-settings:workspaces
  xfce-backdrop-settings:desktop
  org.pulseaudio.pavucontrol:sound
  pavucontrol:sound
  xfce-display-settings:display
  xfce-keyboard-settings:keyboard
  xfce-mouse-settings:mouse
  xfce4-color-settings:color
  xfce4-mime-settings:defaults
  xfce-session-settings:session
  xfce4-accessibility-settings:accessibility
)

# Hide advanced settings launchers while keeping their programs installed.
readonly TECHNICAL_PAGES=(
  xfce-wm-settings
  xfce-wmtweaks-settings
  xfce-workspaces-settings
  xfce-session-settings
  xfce4-color-settings
  panel-preferences
  xfce-settings-editor
  xfce4-settings-editor
  xfce4-power-manager-settings
  xfce4-screensaver-preferences
  xfce4-terminal-settings
  thunar-volman-settings
)

settings_pages() {
  local page launcher="${APPS}/xfce-settings-manager.desktop"
  for page in "${TECHNICAL_PAGES[@]}"; do
    hide "${page}"
  done
  # Anything that starts Settings by name gets our wrapper first, as with Chrome. The launcher
  # keeps the name of the real program: by it the dock knows whose window this is.
  ln -sfn desk-settings /usr/local/bin/xfce4-settings-manager
  sed -i 's|^Exec=.*|Exec=xfce4-settings-manager|' "${launcher}"
}

# The bar and the dock show the name of the launcher: a person knows «Файлы», not «Thunar».
plain_name() {
  local file="${APPS}/$1.desktop"
  sed -i -E '/^\[Desktop Entry\]/,/^\[Desktop Action/ { /^Name(\[[^]]*\])?=/d; }' "${file}"
  sed -i "0,/^\[Desktop Entry\]/s//[Desktop Entry]\nName=$3\nName[ru]=$2/" "${file}"
}

settings_icons() {
  local own=/usr/share/icons/Desk pair file icon
  for pair in "${SETTINGS_ICONS[@]}"; do
    file="${APPS}/${pair%%:*}.desktop"
    [[ -f "${file}" ]] || continue
    icon="$(sed -n 's/^Icon=//p' "${file}" | head -n 1)"
    if [[ -z "${icon}" || "${icon}" == */* ]]; then
      log "no icon name in ${file}"
      continue
    fi
    ln -sfn "desk-set-${pair#*:}.svg" "${own}/apps/scalable/${icon}.svg"
  done
  gtk-update-icon-cache -q -f "${own}"
}

# Files starts in the work folder and names no program in its window title.
files_launcher() {
  local launcher="${APPS}/thunar.desktop" word words
  sed -i '/^\[Desktop Entry\]/,/^\[Desktop Action/ s|^Exec=[^ ]*|Exec=desk-files|' "${launcher}"
  grep -q '^Exec=desk-files' "${launcher}"
  # With this line the dock would start the program over D-Bus and pass Exec by.
  sed -i '/^DBusActivatable=/d' "${launcher}"
  # Files ignores a value or a setting it does not know, and the window would silently stay as it was.
  words="$(sed -nE 's/^readonly [A-Z_]+=([A-Za-z_]+)$/\1/p; s/^ *set_unset \/([a-z-]+) .*/\1/p' \
    /usr/local/bin/desk-files-setup)"
  if [[ -z "${words}" ]]; then
    log "no settings of Files found"
    return 1
  fi
  for word in ${words}; do
    if ! grep -qaF "${word}" "$(command -v thunar-real)"; then
      log "Thunar does not know «${word}»"
      return 1
    fi
  done
}

# Folder icons of the theme that carry a sign of Apple: the folder of templates and the one of
# applications have the «A» of the App Store, a Finder folder the face. Each becomes the plain
# folder of the same size. check-lib.sh looks for the same names on a running desktop.
plain_folders() {
  local theme icon plain
  for theme in "$@"; do
    while IFS= read -r -d '' icon; do
      plain="${icon%/*}/folder.svg"
      [[ "${icon}" != *-symbolic.svg ]] || plain="${icon%/*}/folder-symbolic.svg"
      # Removed first: a copy onto a link would write into its target.
      rm -f "${icon}"
      # A size without a plain folder loses the icon, GTK then takes another size.
      if [[ -f "${plain}" ]]; then cp "${plain}" "${icon}"; fi
    done < <(find "${theme}" -path '*/places/*' ! -type d \( -name '*template*' -o -name '*applications*' \
      -o -name '*appstore*' -o -name '*app-store*' -o -name '*finder*' \) -print0)
    # Aliases that lost their target.
    find "${theme}" -type l ! -exec test -e {} \; -delete
    gtk-update-icon-cache -q -f "${theme}"
  done
}

require_files() {
  local missing=0 file
  for file in "$@"; do
    if [[ ! -e "${file}" ]]; then
      log "missing: ${file}"
      missing=1
    fi
  done
  return "${missing}"
}

hide() {
  local file="${APPS}/$1.desktop"
  [[ -f "${file}" ]] || return 0
  sed -i '/^NoDisplay=/d' "${file}"
  sed -i '0,/^\[Desktop Entry\]/s//[Desktop Entry]\nNoDisplay=true/' "${file}"
}

complete() {
  # The dock silently drops an item whose launcher does not exist: better to fail here.
  require_files "${APPS}/thunar.desktop" "${APPS}/org.xfce.mousepad.desktop" \
    "${APPS}/xfce4-terminal.desktop" "${APPS}/xfce-settings-manager.desktop" \
    "${APPS}/google-chrome.desktop" "${APPS}/desk-claude.desktop" \
    /usr/bin/exo-open-real /usr/bin/chromium-browser /usr/bin/plank \
    /usr/bin/notify-send /usr/bin/xfce4-settings-manager /usr/local/bin/desk-files \
    /usr/bin/gdbus /usr/bin/python3 /usr/bin/ffmpeg /usr/bin/soffice \
    /usr/local/bin/node /usr/local/bin/npm "${APPS}/libreoffice-writer.desktop" \
    "${APPS}/libreoffice-calc.desktop" "${APPS}/libreoffice-impress.desktop"

  # Without them the corners of windows would silently stay square.
  python3 -I -c 'import ctypes; [ctypes.CDLL(name) for name in ("libX11.so.6", "libXext.so.6")]'

  log "locales"
  # Both, so the client changes the language without a new image.
  locale-gen en_US.UTF-8 ru_RU.UTF-8 >/dev/null
  # It would ask at the first start in English whether to rename the client's folders, see
  # /etc/xdg/user-dirs.conf.
  rm -f /etc/xdg/autostart/user-dirs-update-gtk.desktop

  log "dock defaults"
  dconf update

  log "browser"
  # Anything that starts Chrome by name gets our wrapper: /usr/local/bin is first in PATH.
  ln -sfn desk-browser /usr/local/bin/google-chrome
  ln -sfn desk-browser /usr/local/bin/google-chrome-stable
  cp /etc/xdg/mimeapps.list /etc/xdg/xfce-mimeapps.list
  local helpers=/etc/xdg/xfce4/helpers.rc
  mkdir -p /etc/xdg/xfce4
  touch "${helpers}"
  sed -i '/^WebBrowser=/d' "${helpers}"
  echo 'WebBrowser=google-chrome' >>"${helpers}"

  log "claude in every terminal"
  # shellcheck disable=SC2016  # expanded later, in the client's shell
  echo '[[ ":${PATH}:" == *":${HOME}/.local/bin:"* ]] || PATH="${HOME}/.local/bin:${PATH}"' >>/etc/bash.bashrc

  log "menu"
  local name
  for name in chromium foot footclient foot-server debian-xterm debian-uxterm vim htop steam \
    thunar-bulk-rename thunar-settings xfce4-session-logout xfce4-about xfce4-run plank \
    xfce4-web-browser xfce4-mail-reader xfce4-file-manager xfce4-terminal-emulator; do
    hide "${name}"
  done

  log "pages and icons of Settings"
  settings_pages
  settings_icons

  log "folder icons"
  plain_folders /usr/share/icons/MacTahoe /usr/share/icons/MacTahoe-light

  log "files"
  files_launcher

  log "plain names"
  plain_name thunar "Файлы" "Files"
  plain_name org.xfce.mousepad "Блокнот" "Notes"
  plain_name xfce-settings-manager "Настройки" "Settings"

  log "dock: windows belong to their icons"
  # The Thunar window calls itself by the wrapped binary, not by the launcher.
  sed -i '/^StartupWMClass=/d' "${APPS}/thunar.desktop"
  sed -i '0,/^\[Desktop Entry\]/s//[Desktop Entry]\nStartupWMClass=Thunar-real/' "${APPS}/thunar.desktop"
  # The index was built before our launchers were copied: without a rebuild the dock shows a
  # second icon for Claude Code and Chrome until the next package install.
  /var/lib/dpkg/info/bamfdaemon.postinst triggered
  grep -q '^desk-claude.desktop' "${APPS}/bamf-2.index"

  rm -rf /config/.cache /root/.cache /var/lib/apt/lists/*
  log "done"
}

case "${1:-}" in
  prepare) prepare ;;
  complete) complete ;;
  *)
    echo "usage: finish.sh prepare|complete" >&2
    exit 2
    ;;
esac
