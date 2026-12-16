#!/usr/bin/env bash
# Choose the revision a Pages deployment publishes, and check it out.
#
# Deployments are serialized by the `pages` concurrency group, which keeps
# only one pending run: a late-finishing quality run for an older commit can
# replace the pending deployment of a newer one. So no run deploys "its own"
# revision. Every run, once it holds the group, publishes the newest commit on
# main's first-parent history whose Quality - Documentation Site run
# succeeded. Whichever run survives the queue therefore publishes the newest
# checked site, and a deployment never moves the site backwards: every earlier
# deployment published a checked commit that is the same or older.
#
# Inputs (environment):
#   REPOSITORY     owner/repo
#   GH_TOKEN       token with actions: read, to list successful quality runs
#   CHECKED_SHAS   optional newline-separated checked commits (skips the API)
#   MAIN_SHA       optional tip of main, present locally (skips the fetch)
#   MAX_COMMITS    how far back to look on main (default 200)
#   CHECKOUT       check out the chosen revision, detached (default true)
#   GITHUB_OUTPUT  receives deploy=true|false and sha=<revision>
# Run from a clone of the repository.
set -euo pipefail

if [[ "${1:-}" == "--help" || "${1:-}" == "-h" ]]; then
  echo "Usage: REPOSITORY=owner/repo GH_TOKEN=... $0"
  echo "Write deploy=true and sha=<newest checked main commit>, or deploy=false."
  exit 0
fi

: "${GITHUB_OUTPUT:?GITHUB_OUTPUT is required}"
MAX_COMMITS="${MAX_COMMITS:-200}"
CHECKOUT="${CHECKOUT:-true}"

fail() {
  echo "::error title=Pages deploy revision::$*" >&2
  exit 1
}

main_sha="${MAIN_SHA:-}"
if [[ -z "${main_sha}" ]]; then
  : "${REPOSITORY:?REPOSITORY is required to fetch the tip of main}"
  git fetch --quiet --no-tags "https://github.com/${REPOSITORY}.git" refs/heads/main ||
    fail "could not fetch main"
  main_sha="$(git rev-parse FETCH_HEAD)"
fi
[[ "${main_sha}" =~ ^[0-9a-f]{40}$ ]] || fail "could not read the tip of main"

checked="${CHECKED_SHAS:-}"
if [[ -z "${CHECKED_SHAS+set}" ]]; then
  : "${REPOSITORY:?REPOSITORY is required to list quality runs}"
  # Successful quality runs for main itself: pushes and manual dispatches in
  # this repository, never pull requests from a branch that happens to be
  # named main.
  query=".workflow_runs[]
    | select(.head_repository.full_name == \"${REPOSITORY}\")
    | select(.event == \"push\" or .event == \"workflow_dispatch\")
    | .head_sha"
  checked="$(gh api \
    "repos/${REPOSITORY}/actions/workflows/site-quality.yml/runs?branch=main&status=success&per_page=100" \
    --jq "${query}")" || fail "could not list successful quality runs"
fi

chosen=""
while IFS= read -r revision; do
  if [[ -n "${revision}" ]] && grep -Fxq -- "${revision}" <<<"${checked}"; then
    chosen="${revision}"
    break
  fi
done < <(git rev-list --first-parent --max-count="${MAX_COMMITS}" "${main_sha}")

if [[ -z "${chosen}" ]]; then
  echo "deploy=false" >>"${GITHUB_OUTPUT}"
  echo "::notice title=Pages deploy skipped::no checked commit among the last" \
    "${MAX_COMMITS} commits on main (${main_sha})"
  exit 0
fi

if [[ "${CHECKOUT}" == "true" ]]; then
  git checkout --quiet --detach "${chosen}" || fail "could not check out ${chosen}"
fi
{
  echo "deploy=true"
  echo "sha=${chosen}"
} >>"${GITHUB_OUTPUT}"
if [[ "${chosen}" == "${main_sha}" ]]; then
  echo "Deploying ${chosen}, the tip of main"
else
  echo "Deploying ${chosen}, the newest checked commit on main (tip ${main_sha})"
fi
