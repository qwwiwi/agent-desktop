#!/usr/bin/env bash
# Collect the look of the desktop in /out: third-party themes at pinned commits, without
# Apple marks, plus our own icons, dock theme and wallpaper.
set -euo pipefail

readonly OUT=/out SRC=/src ASSETS=/assets
readonly THEMES="${OUT}/usr/share/themes" ICONS="${OUT}/usr/share/icons"
readonly DOC="${OUT}/usr/share/doc/agent-desktop"

log() { echo "[themes] $*"; }

fetch() {
  local name="$1" commit="$2"
  if [[ ! "${commit}" =~ ^[0-9a-f]{40}$ ]]; then
    log "bad commit for ${name}: ${commit}"
    exit 1
  fi
  log "fetching ${name} ${commit}"
  git init -q "${SRC}/${name}"
  git -C "${SRC}/${name}" fetch -q --depth 1 "https://github.com/vinceliuice/${name}.git" "${commit}"
  git -C "${SRC}/${name}" -c advice.detachedHead=false checkout -q FETCH_HEAD
}

mkdir -p "${SRC}" "${THEMES}" "${ICONS}" "${DOC}/licenses" "${DOC}/sources"
fetch MacTahoe-gtk-theme "${GTK_THEME_COMMIT}"
fetch MacTahoe-icon-theme "${ICON_THEME_COMMIT}"
fetch WhiteSur-cursors "${CURSOR_THEME_COMMIT}"

# ---- windows and controls ----
log "GTK and xfwm4 theme"
mkdir -p /tmp/theme
tar -xJf "${SRC}/MacTahoe-gtk-theme/release/MacTahoe-Light.tar.xz" -C /tmp/theme
theme="${THEMES}/Desk-Light"
mkdir -p "${theme}"
# Only the parts XFCE uses: the GNOME Shell and Cinnamon parts stay out.
for part in gtk-2.0 gtk-3.0 gtk-4.0 xfwm4 index.theme; do
  cp -r "/tmp/theme/MacTahoe-Light/${part}" "${theme}/"
done
sed -i 's/MacTahoe-Light/Desk-Light/g; s/^Comment=.*/Comment=MacTahoe-Light (MIT) with Desk changes/' \
  "${theme}/index.theme"
cat "${ASSETS}/gtk-overrides.css" >>"${theme}/gtk-3.0/gtk.css"
# No underlined letters in menus, as in macOS. GTK 3 reads this file together with the theme; it is
# the switch its text widget asks before it draws the line (gtk-auto-mnemonics is ignored since 3.10).
printf '\n[Settings]\ngtk-enable-mnemonics=false\n' >>"${theme}/gtk-3.0/settings.ini"
# Window titles: dark enough on the light title bar.
sed -i 's/^active_text_color=.*/active_text_color=#0a0a0a/; s/^inactive_text_color=.*/inactive_text_color=#6e6e6a/' \
  "${theme}/xfwm4/themerc"
# Round lower corners: the line of the frame here, the window itself is cut by desk_corners.py.
python3 "${ASSETS}/make_corners.py" "${theme}/xfwm4"
# The same controls for Settings on a phone, see /usr/local/bin/desk-settings.
install -D -m 644 "${ASSETS}/settings-phone.css" "${THEMES}/Desk-Light-Settings/gtk-3.0/gtk.css"
# The same frame for a narrow screen: a title bar of 52 px and buttons to hit with a finger.
# desk_layout.py switches between the two.
phone="${THEMES}/Desk-Light-Phone"
mkdir -p "${phone}"
cp -r "${theme}/xfwm4" "${phone}/"
sed 's/Desk-Light/Desk-Light-Phone/g' "${theme}/index.theme" >"${phone}/index.theme"
python3 "${ASSETS}/make_phone_frame.py" "${phone}/xfwm4" --height 52
# Red, yellow and green window buttons with a sign that is always seen, on a computer in the same size.
python3 "${ASSETS}/make_buttons.py" "${theme}/xfwm4"
python3 "${ASSETS}/make_buttons.py" "${phone}/xfwm4" --size 56 52 --radius 15
for picture in "${theme}"/xfwm4/*.svg "${phone}"/xfwm4/*.svg; do
  rsvg-convert "${picture}" -o "${picture%.svg}.png"
  rm "${picture}"
done

# ---- icons and cursors ----
log "icons"
bash "${SRC}/MacTahoe-icon-theme/install.sh" -d "${ICONS}" >/dev/null
rm -rf "${ICONS}/MacTahoe-dark"
# The set of big application and device icons copies Apple's own (Finder, Safari, App Store,
# an iMac with the logo): drop it whole and keep only the browser icon.
find "${ICONS}/MacTahoe/apps/scalable" -mindepth 1 ! -name 'google-chrome.svg' -delete
find "${ICONS}/MacTahoe/devices/scalable" -mindepth 1 -delete
# The start-here icon is the Apple logo itself.
find "${ICONS}/MacTahoe" "${ICONS}/MacTahoe-light" \( -name '*start-here*' -o -name '*folder-apple*' \
  -o -name '*folder-mac*' -o -name '*apple-i*' -o -name '*vnd.apple*' -o -name '*x-apple*' \
  -o -name '*ipod*' -o -name '*appledouble*' \) -delete
# Then the aliases that lost their target.
find "${ICONS}/MacTahoe" "${ICONS}/MacTahoe-light" -xtype l -delete

cp -r "${SRC}/WhiteSur-cursors/dist" "${ICONS}/WhiteSur-cursors"

log "our icons"
own="${ICONS}/Desk"
mkdir -p "${own}/apps/scalable"
cat >"${own}/index.theme" <<'INDEX'
[Icon Theme]
Name=Desk
Comment=Application icons of the Desk desktop
Inherits=MacTahoe-light,elementary-xfce,hicolor
Directories=apps/scalable

[apps/scalable]
Context=Applications
Size=64
MinSize=16
MaxSize=512
Type=Scalable
INDEX
cp "${ASSETS}"/icons/*.svg "${own}/apps/scalable/"
alias_icons() {
  local target="$1" name
  shift
  for name in "$@"; do
    ln -s "${target}.svg" "${own}/apps/scalable/${name}.svg"
  done
}
alias_icons desk-files org.xfce.thunar Thunar thunar system-file-manager org.xfce.filemanager file-manager
alias_icons desk-editor org.xfce.mousepad mousepad accessories-text-editor text-editor
alias_icons desk-settings org.xfce.settings.manager preferences-desktop preferences-system
alias_icons desk-terminal utilities-terminal org.xfce.terminal org.xfce.terminalemulator terminal

for name in Desk MacTahoe MacTahoe-light; do
  rm -f "${ICONS}/${name}/icon-theme.cache"
  gtk-update-icon-cache -q -f "${ICONS}/${name}"
done

# ---- dock, wallpaper, menu icon ----
log "dock theme, wallpaper, menu icon"
install -D -m 644 "${ASSETS}/dock.theme" "${OUT}/usr/share/plank/themes/Desk/dock.theme"
install -D -m 644 "${ASSETS}/dock-bar.theme" "${OUT}/usr/share/plank/themes/Desk-Bar/dock.theme"
python3 "${ASSETS}/make_wallpaper.py" /tmp/wallpaper.svg --width 2560 --height 1600
python3 "${ASSETS}/make_wallpaper.py" /tmp/wallpaper-phone.svg --width 2560 --height 1600 --phone
mkdir -p "${OUT}/usr/share/backgrounds/desk" "${OUT}/usr/share/selkies/www"
# The sources go along: check.sh reads the colours of the wallpapers from them.
install -m 644 /tmp/wallpaper.svg /tmp/wallpaper-phone.svg "${DOC}/"
rsvg-convert /tmp/wallpaper.svg -o "${OUT}/usr/share/backgrounds/desk/desk-light.png"
rsvg-convert /tmp/wallpaper-phone.svg -o "${OUT}/usr/share/backgrounds/desk/desk-phone.png"
install -D -m 644 "${ASSETS}/icons/desk.svg" "${OUT}/usr/share/pixmaps/desk.svg"
rsvg-convert -w 512 -h 512 "${ASSETS}/icons/desk.svg" -o "${OUT}/usr/share/selkies/www/icon.png"

# ---- licences and sources that travel with the image ----
log "licences"
cp "${SRC}/MacTahoe-gtk-theme/COPYING" "${DOC}/licenses/MacTahoe-gtk-theme.MIT.txt"
cp "${SRC}/MacTahoe-icon-theme/COPYING" "${DOC}/licenses/MacTahoe-icon-theme.GPL-3.0.txt"
cp "${SRC}/WhiteSur-cursors/LICENSE" "${DOC}/licenses/WhiteSur-cursors.GPL-3.0.txt"
# The cursors are compiled files, so their drawings go along. The icons are SVG: they are
# their own source.
git -C "${SRC}/WhiteSur-cursors" archive --prefix=WhiteSur-cursors/ HEAD src build.sh LICENSE README.md |
  xz -9 >"${DOC}/sources/WhiteSur-cursors-src.tar.xz"
cat >"${DOC}/THIRD-PARTY.txt" <<NOTICE
Third-party parts of the Desk desktop look

MacTahoe-gtk-theme, MIT, https://github.com/vinceliuice/MacTahoe-gtk-theme
  commit ${GTK_THEME_COMMIT}
  installed as Desk-Light, its window frame also as Desk-Light-Phone with a higher title
  bar; changed: name, colours of the panel and window titles, window buttons,
  lower corners; GNOME Shell, Cinnamon, Unity and Metacity parts removed
MacTahoe-icon-theme, GPL-3.0, https://github.com/vinceliuice/MacTahoe-icon-theme
  commit ${ICON_THEME_COMMIT}
  changed: application and device icons and all images of the Apple logo removed; folder icons
  with a sign of Apple replaced by the plain folder
WhiteSur-cursors, GPL-3.0, https://github.com/vinceliuice/WhiteSur-cursors
  commit ${CURSOR_THEME_COMMIT}
  not changed; source: sources/WhiteSur-cursors-src.tar.xz
NOTICE

log "done"
