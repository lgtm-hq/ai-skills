#!/usr/bin/env bash
# Type-check the documentation site with astro check.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: $0"
  echo "Run astro check for apps/site."
  exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
export ASTRO_TELEMETRY_DISABLED=1

cd "${ROOT}/apps/site"
bun install --frozen-lockfile
bun run check
