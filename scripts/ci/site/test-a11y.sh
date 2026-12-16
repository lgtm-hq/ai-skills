#!/usr/bin/env bash
# Build the site for GitHub Pages and check it in Chromium: axe WCAG 2.1/2.2 AA
# in the light and dark themes at 390px and 1280px, keyboard patterns, the
# Markdown mirrors and Pagefind search.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: $0"
  echo "Build apps/site with the Pages base and run its Playwright suite."
  exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
# shellcheck source=scripts/ci/site/defaults.env
source "${ROOT}/scripts/ci/site/defaults.env"

cd "${ROOT}/apps/site"
bun install --frozen-lockfile
if [[ -n "${CI:-}" ]]; then
  bunx playwright install --with-deps chromium
else
  bunx playwright install chromium
fi

# The suite serves dist/ under the production base, so build with it.
ASTRO_BASE="${ASTRO_BASE_DEFAULT}" "${ROOT}/scripts/ci/site/build.sh"
ASTRO_BASE="${ASTRO_BASE_DEFAULT}" E2E_PORT="${SITE_PREVIEW_PORT_DEFAULT}" bun run test:a11y
