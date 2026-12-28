#!/usr/bin/env bash
# Install Google Chrome from Google's signed apt repository. Runs as root in the background.
set -euo pipefail

# HOME is /config for every process here. The Chrome package would leave root's files in the
# client's home folder, and the client could no longer choose default programs.
export HOME=/root

readonly REPO=https://dl.google.com/linux
readonly KEY=/etc/apt/keyrings/google-chrome.asc
readonly PINNED=/etc/desk/chrome-key # from versions.env, see the Dockerfile
readonly PACKAGE=google-chrome-stable
readonly STATUS=/run/desk-chrome.status
readonly BIN=/opt/google/chrome/google-chrome
readonly LAUNCHER=/usr/bin/google-chrome-stable
export DEBIAN_FRONTEND=noninteractive

log() { echo "[desk-chrome] $*"; }

# desk-browser reads this file: installing, ready or failed.
set_status() { echo "$1" >"${STATUS}"; chmod 644 "${STATUS}"; }

# The program file alone proves nothing: it is there before the package is configured.
installed() {
  # shellcheck disable=SC2016  # a field of dpkg-query, not a variable
  [[ -x "${BIN}" && "$(dpkg-query -W -f '${db:Status-Status}' "${PACKAGE}" 2>/dev/null)" == installed ]]
}

# Primary keys in a file, one in a line. A key of somebody else can carry the right one inside.
primary() { # HOME_OF_GPG FILE
  gpg --homedir "$1" --batch --with-colons --show-keys "$2" 2>/dev/null |
    awk -F: '$1 == "pub" { next_is = 1 } $1 == "fpr" && next_is { print $10; next_is = 0 }'
}

# apt believes every key in its file, so only the pinned one gets there, whatever was downloaded.
take_key() { # DOWNLOADED
  local pin home done=1
  pin="$(cat "${PINNED}" 2>/dev/null)" || pin=""
  if [[ ! "${pin}" =~ ^[0-9A-F]{40}$ ]]; then
    log "the image names no key of Google"
    return 1
  fi
  home="$(mktemp -d)"
  gpg --homedir "${home}" --batch --quiet --import "$1" 2>/dev/null || true
  gpg --homedir "${home}" --batch --quiet --armor --export "${pin}" >"${home}/key.asc" 2>/dev/null || true
  if [[ "$(primary "${home}" "${home}/key.asc")" == "${pin}" ]]; then
    install -m 644 "${home}/key.asc" "${KEY}" && done=0
  else
    log "the key from ${REPO} is not the pinned one"
  fi
  rm -rf "${home}"
  return "${done}"
}

install_once() {
  local got
  # A stop during an earlier install leaves dpkg half way, and then apt refuses to work.
  dpkg --force-confold --configure -a </dev/null || log "dpkg could not finish an earlier install"
  install -d -m 755 "$(dirname "${KEY}")"
  got="$(mktemp)"
  if ! curl -fsSL --connect-timeout 20 --max-time 60 -o "${got}" "${REPO}/linux_signing_key.pub" ||
    ! take_key "${got}"; then
    rm -f "${got}"
    return 1
  fi
  rm -f "${got}"
  # apt checks the signature. The package keeps its own source in a file of the same name.
  echo "deb [arch=amd64 signed-by=${KEY}] ${REPO}/chrome/deb/ stable main" \
    >/etc/apt/sources.list.d/google-chrome.list
  apt-get update -qq || return 1
  apt-get install -y -qq --no-install-recommends --fix-broken "${PACKAGE}" </dev/null || return 1
  installed
}

# Without user namespaces Chrome dies at the start unless it gets --no-sandbox. The flag sits in
# the program that every link ends in: `claude auth login` and xdg-open know nothing of
# desk-browser. A new container gets a new Chrome, so this belongs to the image. The service
# uses the same launcher. setsid: Chrome opened by `claude auth login` would
# close together with its terminal.
put_launcher() {
  if [[ "$(dpkg-divert --truename "${LAUNCHER}")" == "${LAUNCHER}" ]]; then
    dpkg-divert --quiet --local --rename --divert "${LAUNCHER}.distrib" --add "${LAUNCHER}" || return 1
  fi
  printf '%s\n' '#!/bin/sh' "exec setsid ${BIN} --no-sandbox --test-type --no-first-run \\" \
    '  --no-default-browser-check --password-store=basic "$@"' >"${LAUNCHER}.desk" || return 1
  chmod 755 "${LAUNCHER}.desk"
  mv -f "${LAUNCHER}.desk" "${LAUNCHER}"
}

if installed; then
  put_launcher
  set_status ready
  log "already installed"
  exit 0
fi

if [[ "$(dpkg --print-architecture)" != "amd64" ]]; then
  set_status failed
  log "Google Chrome for Linux needs amd64"
  exit 1
fi

set_status installing

for pause in 5 15 30 60 0; do
  if install_once && put_launcher; then
    rm -rf /var/lib/apt/lists/*
    set_status ready
    log "installed: $("${BIN}" --version 2>/dev/null || true)"
    exit 0
  fi
  log "attempt failed, next in ${pause}s"
  sleep "${pause}"
done

set_status failed
exit 1
