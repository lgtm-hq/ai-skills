#!/usr/bin/env bash
# Decide whether this Pages deployment may publish its revision.
#
# Quality runs for two pushes to main can finish out of order. A completion
# for an older commit must not replace the site built from a newer one, so a
# workflow_run deployment proceeds only when its head_sha is still the tip of
# main. Manual dispatches from main always proceed.
#
# Inputs (environment):
#   EVENT_NAME       github.event_name
#   HEAD_SHA         the revision this run would deploy
#   REPOSITORY       owner/repo, used to read the tip of main
#   MAIN_SHA         optional; the current tip of main (skips the lookup)
#   GITHUB_OUTPUT    receives deploy=true|false
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: EVENT_NAME=... HEAD_SHA=... REPOSITORY=owner/repo $0"
  echo "Write deploy=true when HEAD_SHA may be published, deploy=false when superseded."
  exit 0
fi

: "${EVENT_NAME:?EVENT_NAME is required}"
: "${HEAD_SHA:?HEAD_SHA is required}"
: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"

if [[ ! "${HEAD_SHA}" =~ ^[0-9a-f]{40}$ ]]; then
  echo "::error title=Pages deploy guard::HEAD_SHA is not a full commit SHA: ${HEAD_SHA}" >&2
  exit 1
fi

if [[ "${EVENT_NAME}" == "workflow_dispatch" ]]; then
  echo "deploy=true" >>"${GITHUB_OUTPUT}"
  echo "Manual dispatch: deploying ${HEAD_SHA}"
  exit 0
fi

main_sha="${MAIN_SHA:-}"
if [[ -z "${main_sha}" ]]; then
  : "${REPOSITORY:?REPOSITORY is required to read the tip of main}"
  main_sha="$(git ls-remote "https://github.com/${REPOSITORY}.git" refs/heads/main | cut -f1)"
fi
if [[ ! "${main_sha}" =~ ^[0-9a-f]{40}$ ]]; then
  echo "::error title=Pages deploy guard::could not read the tip of main" >&2
  exit 1
fi

if [[ "${main_sha}" == "${HEAD_SHA}" ]]; then
  echo "deploy=true" >>"${GITHUB_OUTPUT}"
  echo "Deploying ${HEAD_SHA}, the tip of main"
else
  echo "deploy=false" >>"${GITHUB_OUTPUT}"
  echo "::notice title=Pages deploy skipped::${HEAD_SHA} is superseded by ${main_sha} on main;" \
    "the newer revision deploys when its quality run passes"
fi
