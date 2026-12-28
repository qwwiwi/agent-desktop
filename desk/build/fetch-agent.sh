#!/usr/bin/env bash
# Download only data. check-agent.sh verifies the binary in a separate stage.
set -euo pipefail

releases=https://downloads.claude.ai/claude-code-releases
mkdir -p /out
curl -fsSL --proto '=https' "${releases}/${CLAUDE_VERSION}/linux-x64/claude" -o "/out/${CLAUDE_VERSION}"
