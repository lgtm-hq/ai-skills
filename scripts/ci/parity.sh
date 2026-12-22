#!/usr/bin/env bash
# Reject rewriting a snapshot even when its index changes in the same PR.
set -euo pipefail

if [[ -n ${PARITY_BASE:-} ]]; then
  git diff --exit-code --no-renames --diff-filter=DMT "$PARITY_BASE" HEAD -- \
    ':(glob)docs/parity/evidence/*/raw/**' \
    ':(exclude,glob)docs/parity/evidence/*/raw/INDEX.sha256'
fi
uv run --no-sync ai-skills-engine parity generate --check
