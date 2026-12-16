#!/usr/bin/env bash
# Decide whether this Pages deployment may publish its revision.
#
# Quality runs for two pushes to main can finish out of order, and the quality
# workflow only runs for pushes that touch site inputs. A workflow_run
# deployment of HEAD_SHA therefore proceeds when HEAD_SHA is the tip of main,
# or when every later commit on main leaves the site inputs unchanged (that
# later commit starts no quality run of its own, and the site it would build is
# the one HEAD_SHA builds). It is skipped when a later commit changed a site
# input: that commit's own quality run deploys the newer site. Manual
# dispatches from main always proceed.
#
# SITE_INPUTS must list the same paths as the push filter in
# .github/workflows/site-quality.yml; tests/test_site_deploy_guard.py checks it.
#
# Inputs (environment):
#   EVENT_NAME       github.event_name
#   HEAD_SHA         the revision this run would deploy
#   REPOSITORY       owner/repo, used to fetch the tip of main
#   MAIN_SHA         optional; the tip of main, already present locally
#                    (skips the fetch)
#   GITHUB_OUTPUT    receives deploy=true|false
# Run from a clone that contains HEAD_SHA.
set -euo pipefail

SITE_INPUTS=(
  apps/site
  docs
  skills
  bundles.yaml
  vendors.yaml
  pyproject.toml
  scripts/ci/site
  .github/workflows/site-quality.yml
)

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: EVENT_NAME=... HEAD_SHA=... REPOSITORY=owner/repo $0"
  echo "Write deploy=true when HEAD_SHA may be published, deploy=false when superseded."
  echo "Site inputs: ${SITE_INPUTS[*]}"
  exit 0
fi

: "${EVENT_NAME:?EVENT_NAME is required}"
: "${HEAD_SHA:?HEAD_SHA is required}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

fail() {
  echo "::error title=Pages deploy guard::$*" >&2
  exit 1
}

decide() {
  echo "deploy=$1" >>"${GITHUB_OUTPUT}"
}

[[ "${HEAD_SHA}" =~ ^[0-9a-f]{40}$ ]] || fail "HEAD_SHA is not a full commit SHA: ${HEAD_SHA}"

if [[ "${EVENT_NAME}" == "workflow_dispatch" ]]; then
  decide true
  echo "Manual dispatch: deploying ${HEAD_SHA}"
  exit 0
fi

main_sha="${MAIN_SHA:-}"
if [[ -z "${main_sha}" ]]; then
  : "${REPOSITORY:?REPOSITORY is required to fetch the tip of main}"
  git fetch --quiet --no-tags "https://github.com/${REPOSITORY}.git" refs/heads/main ||
    fail "could not fetch main"
  main_sha="$(git rev-parse FETCH_HEAD)"
fi
[[ "${main_sha}" =~ ^[0-9a-f]{40}$ ]] || fail "could not read the tip of main"

if [[ "${main_sha}" == "${HEAD_SHA}" ]]; then
  decide true
  echo "Deploying ${HEAD_SHA}, the tip of main"
  exit 0
fi

if ! git merge-base --is-ancestor "${HEAD_SHA}" "${main_sha}" 2>/dev/null; then
  decide false
  echo "::notice title=Pages deploy skipped::${HEAD_SHA} is not on main (${main_sha})"
  exit 0
fi

changed="$(git diff --name-only "${HEAD_SHA}" "${main_sha}" -- "${SITE_INPUTS[@]}")" ||
  fail "could not compare ${HEAD_SHA} with ${main_sha}"
if [[ -z "${changed}" ]]; then
  decide true
  echo "Deploying ${HEAD_SHA}: later commits up to ${main_sha} leave the site inputs unchanged"
else
  decide false
  echo "::notice title=Pages deploy skipped::${HEAD_SHA} is superseded by site changes on main" \
    "up to ${main_sha}; their quality run deploys the newer site"
fi
