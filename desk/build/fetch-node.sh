#!/usr/bin/env bash
# Download Node.js from nodejs.org, only if it is exactly the archive that versions.env names.
# Ubuntu 24.04 has Node 18, which gets no more fixes. Headers and manuals stay out.
set -euo pipefail

name="node-v${NODE_VERSION}-linux-x64"
work="$(mktemp -d)"
curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/${name}.tar.gz" -o "${work}/node.tar.gz"
echo "${NODE_SHA256}  ${work}/node.tar.gz" | sha256sum --check --quiet -

mkdir -p /out/usr/local /out/usr/share/doc/nodejs
tar -xzf "${work}/node.tar.gz" -C "${work}"
cp "${work}/${name}/LICENSE" /out/usr/share/doc/nodejs/copyright
cp -a "${work}/${name}/bin" "${work}/${name}/lib" /out/usr/local/
# `npm install -g` puts programs into the home folder: no sudo, and they outlive an update of the
# machine, which brings a new container.
# shellcheck disable=SC2016  # npm puts the home folder in by itself
echo 'prefix=${HOME}/.local' >/out/usr/local/lib/node_modules/npm/npmrc
chown -R root:root /out
rm -rf "${work}"
echo "[node] $(/out/usr/local/bin/node --version)"
