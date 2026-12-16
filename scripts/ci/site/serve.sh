#!/usr/bin/env bash
# Serve apps/site/dist in the background for Lighthouse and wait until it answers.
# The server keeps running for later steps of the same job.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: $0"
  echo "Start astro preview for apps/site/dist on 127.0.0.1 and wait for it."
  exit 0
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
# shellcheck source=scripts/ci/site/defaults.env
source "${ROOT}/scripts/ci/site/defaults.env"

PORT="${SITE_PREVIEW_PORT:-${SITE_PREVIEW_PORT_DEFAULT}}"
BASE="${ASTRO_BASE:-/}"
URL="http://127.0.0.1:${PORT}${BASE}"
LOG="${RUNNER_TEMP:-${TMPDIR:-/tmp}}/site-preview.log"
export ASTRO_TELEMETRY_DISABLED=1

cd "${ROOT}/apps/site"
ASTRO_BASE="${BASE}" nohup bunx astro preview --host 127.0.0.1 --port "${PORT}" >"${LOG}" 2>&1 &

for _ in $(seq 1 60); do
  if curl --silent --fail --output /dev/null "${URL}"; then
    echo "Serving apps/site/dist at ${URL}"
    exit 0
  fi
  sleep 1
done

echo "::error title=Site preview::astro preview did not answer at ${URL} within 60s" >&2
cat "${LOG}" >&2
exit 1
