#!/usr/bin/env bash
# Use a clean, non-editable site directory and uv-managed standalone CPython.
set -euo pipefail
(cd npm/ai-skills && bun install --frozen-lockfile --ignore-scripts)
if [[ "$1" == launcher ]]; then
  (cd npm/ai-skills && bun run build:launcher && bun scripts/check-pack.ts)
else
  echo 'Native runtimes are unsigned until platform signing is available.'
fi
export UV_PROJECT_ENVIRONMENT="$PWD/dist/build/.venv"
# A source-only change need not change the version or pyproject timestamp.
uv run --locked --python 3.14 --managed-python --no-dev --no-editable --reinstall-package ai-skills \
  python scripts/ci/npm/package_runtime.py "$1"
if [[ "$1" == native ]]; then
  uv run --no-project python scripts/ci/check_payload_budget.py --native dist/runtime/ai-skills-*.tgz
fi
