#!/usr/bin/env bash
# Build the documentation site, index it with Pagefind and verify the agent
# artifacts (llms.txt, task packets, catalog.json and Markdown mirrors).
#
# ASTRO_BASE selects the path prefix: unset builds for GitHub Pages
# (/ai-skills/); `/` builds for offline link checks and Lighthouse.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: $0"
  echo "Build apps/site into apps/site/dist (ASTRO_BASE overrides the base path)."
  exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
# shellcheck source=scripts/ci/site/defaults.env
source "${ROOT}/scripts/ci/site/defaults.env"

export ASTRO_BASE="${ASTRO_BASE:-${ASTRO_BASE_DEFAULT}}"
export ASTRO_TELEMETRY_DISABLED=1

cd "${ROOT}/apps/site"
bun install --frozen-lockfile
bun run build

echo "Site built at apps/site/dist (ASTRO_BASE=${ASTRO_BASE})"
