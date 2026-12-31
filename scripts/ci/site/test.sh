#!/usr/bin/env bash
# Run the documentation site tests: Vitest unit tests (generators, routes and
# WCAG contrast of the theme tokens), then the browser accessibility suite.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: $0"
  echo "Run Vitest, then scripts/ci/site/test-a11y.sh, for apps/site."
  exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"

cd "${ROOT}/apps/site"
bun install --frozen-lockfile
bun run theme
# The JSON file is what CI counts and reports; Playwright empties test-results/.
bun run test --reporter=default --reporter=json --outputFile.json=vitest-results.json

"${ROOT}/scripts/ci/site/test-a11y.sh"
