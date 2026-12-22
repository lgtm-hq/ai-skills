#!/usr/bin/env bash
# Reject rewriting a snapshot even when its index changes in the same PR.
set -euo pipefail

if [[ -n ${PARITY_BASE:-} ]]; then
  git diff --exit-code --no-renames --diff-filter=DMT "$PARITY_BASE" HEAD -- \
    ':(glob)docs/parity/evidence/*/raw/**' \
    ':(exclude,glob)docs/parity/evidence/*/raw/INDEX.sha256'
fi
# Check both schema resources before the gateway job refreshes package data.
package_version="$(bun -e 'console.log(require("./npm/ai-skills/package.json").version)')"
uv run --no-sync ai-skills-engine package-sync --check --version "$package_version"
uv run --no-sync ai-skills-engine parity generate --check
