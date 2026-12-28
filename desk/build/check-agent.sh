#!/usr/bin/env bash
# Take Claude Code over only if it is exactly the program that versions.env names, and nothing else.
#   check-agent.sh FOLDER_OF_THE_INSTALLER NEW_FOLDER
set -euo pipefail

found="$(ls -A "$1")"
program="$1/${CLAUDE_VERSION}"
if [[ "${found}" != "${CLAUDE_VERSION}" || ! -f "${program}" || -L "${program}" ]]; then
  echo "[agent] expected only Claude Code ${CLAUDE_VERSION}, got: ${found}" >&2
  exit 1
fi
if ! echo "${CLAUDE_SHA256}  ${program}" | sha256sum --check --quiet -; then
  echo "[agent] this is not the program that CLAUDE_SHA256 in versions.env names" >&2
  exit 1
fi
mkdir -p "$2"
install -m 755 "${program}" "$2/${CLAUDE_VERSION}"
echo "[agent] Claude Code ${CLAUDE_VERSION} is the pinned one"
