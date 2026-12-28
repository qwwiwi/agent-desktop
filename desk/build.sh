#!/usr/bin/env bash
# Build the desktop image with one command: ./build.sh [--release] [image tag]
# --release builds without the layer cache: fresh Ubuntu packages. Without it
# the same machine takes the old layers again.
# Extra arguments for docker build: DESK_BUILD_ARGS="--progress=plain" ./build.sh
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")"
release=0
if [[ "${1:-}" == --release ]]; then
  release=1
  shift
fi
if (($# > 1)) || [[ "${1:-}" == -* ]]; then
  echo "usage: ./build.sh [--release] [image tag]" >&2
  exit 2
fi
readonly TAG="${1:-agent-desktop:dev}"
readonly VERSIONS=versions.env

log() { echo "[build] $*"; }
value() { sed -n "s/^$1=//p" "${VERSIONS}"; }

# What only a person can fill in: nobody but the publisher can tell which program is the right one.
missing=0
pinned() { # NAME PATTERN WHAT
  [[ "$(value "$1")" =~ ^$2$ ]] && return
  log "$1 in ${VERSIONS} is empty or wrong: $3" >&2
  missing=1
}
pinned CLAUDE_VERSION '[0-9]+\.[0-9]+\.[0-9]+' "an exact version of Claude Code is needed"
pinned CLAUDE_SHA256 '[0-9a-f]{64}' "the sum that Anthropic names for linux-x64 of this version"
pinned CHROME_KEY '[0-9A-F]{40}' "the fingerprint of the key of Google, 40 digits without spaces"
if ((release)); then # an everyday build looks these up, and then they are committed
  committed="a release takes only what is committed, build once without --release"
  pinned BASE_DIGEST 'sha256:[0-9a-f]{64}' "${committed}"
  pinned NODE_VERSION '22(\.[0-9]+){2}' "${committed}"
  pinned NODE_SHA256 '[0-9a-f]{64}' "${committed}"
elif [[ -n "$(value NODE_VERSION)$(value NODE_SHA256)" ]]; then # a slip must not pass for no pin
  both="leave both NODE_VERSION and NODE_SHA256 empty for the newest 22"
  pinned NODE_VERSION '22(\.[0-9]+){2}' "${both}"
  pinned NODE_SHA256 '[0-9a-f]{64}' "${both}"
fi
if ((missing)); then
  log "nothing is built" >&2
  exit 1
fi

base_image="$(value BASE_IMAGE)"
base_digest="$(value BASE_DIGEST)"

# Every build uses the pinned bytes. An empty BASE_DIGEST takes the newest base and pins it.
if [[ ! "${base_digest}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
  base_tag="$(value BASE_TAG)"
  log "base image is not pinned yet: resolving ${base_image}:${base_tag}"
  docker pull -q "${base_image}:${base_tag}" >/dev/null
  base_digest="$(docker image inspect --format '{{join .RepoDigests "\n"}}' "${base_image}:${base_tag}" |
    sed -n "s|^${base_image}@||p" | head -n 1)"
  if [[ ! "${base_digest}" =~ ^sha256:[0-9a-f]{64}$ ]]; then
    log "cannot read the digest of ${base_image}:${base_tag}" >&2
    exit 1
  fi
  sed -i.bak "s|^BASE_DIGEST=.*|BASE_DIGEST=${base_digest}|" "${VERSIONS}"
  rm -f "${VERSIONS}.bak"
  log "pinned ${base_digest} in ${VERSIONS}: commit this change"
fi

# The same for Node.js: an empty pin takes the newest 22 and the sum that nodejs.org names for it.
if [[ -z "$(value NODE_VERSION)" ]]; then
  log "Node.js is not pinned yet: asking nodejs.org"
  found="$(curl -fsSL https://nodejs.org/dist/latest-v22.x/SHASUMS256.txt |
    sed -nE 's/^([0-9a-f]{64})  node-v(22\.[0-9]+\.[0-9]+)-linux-x64\.tar\.gz$/\2 \1/p' | head -n 1)"
  if [[ -z "${found}" ]]; then
    log "nodejs.org names no archive of Node.js 22" >&2
    exit 1
  fi
  sed -i.bak -e "s|^NODE_VERSION=.*|NODE_VERSION=${found% *}|" \
    -e "s|^NODE_SHA256=.*|NODE_SHA256=${found#* }|" "${VERSIONS}"
  rm -f "${VERSIONS}.bak"
  log "pinned Node.js ${found% *} in ${VERSIONS}: commit this change"
fi

args=(--build-arg "BASE_REF=${base_image}@${base_digest}")
for name in GTK_THEME_COMMIT ICON_THEME_COMMIT CURSOR_THEME_COMMIT NODE_VERSION NODE_SHA256 \
  CLAUDE_VERSION CLAUDE_SHA256 CHROME_KEY; do
  args+=(--build-arg "${name}=$(value "${name}")")
done
if ((release)); then args+=(--no-cache); fi
read -r -a extra <<<"${DESK_BUILD_ARGS:-}"

log "building ${TAG}"
started="$(date +%s)"
docker build "${args[@]}" ${extra[@]+"${extra[@]}"} -t "${TAG}" .
log "done in $(($(date +%s) - started))s, size $(docker image inspect --format '{{.Size}}' "${TAG}" |
  awk '{printf "%.2f GB", $1 / 1e9}')"
