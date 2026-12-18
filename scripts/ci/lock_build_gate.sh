#!/usr/bin/env bash
# Verify ai-skills.lock and rebuild every capability artifact offline from it.
#
# 1. lock --fetch fills the source cache for the committed lock only; it never
#    resolves or moves a pin, and fetched bytes must match each sourceDigest.
# 2. lock --check fails if the lock is stale or differs from a cache-only rebuild.
# 3. build rebuilds dist/artifacts/ from the lock and cache without network and
#    fails if any artifactDigest differs from the lock.
# 4. The rewritten and dead vendor links (ADR 0012) of the build are printed
#    and, in GitHub Actions, added to the job summary. They never fail the job.

set -euo pipefail

uv run ai-skills-engine lock --fetch
uv run ai-skills-engine lock --check
uv run ai-skills-engine build

if ! summary=$(uv run python -m ai_skills_engine.artifacts.link_summary dist/artifacts/index.json); then
  echo "warning: vendor link summary unavailable" >&2
  summary=""
fi
if [[ -n "$summary" ]]; then
  printf '%s\n' "$summary"
  if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
    printf '%s\n' "$summary" >>"$GITHUB_STEP_SUMMARY"
  fi
fi
