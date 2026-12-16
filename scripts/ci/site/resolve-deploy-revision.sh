#!/usr/bin/env bash
# Choose the revision a Pages deployment publishes, and check it out.
#
# Deployments are serialized by the `pages` concurrency group, which keeps
# only one pending run: a late-finishing quality run for an older commit can
# replace the pending deployment of a newer one. So no run deploys "its own"
# revision. Every run, once it holds the group, publishes the newest commit on
# main's first-parent history whose Quality - Documentation Site run
# succeeded. Whichever run survives the queue therefore publishes the newest
# checked site.
#
# Run results are not a stable record: rerunning a deployed commit's quality
# run removes it from the successful set while it runs, and for good if the
# rerun fails. So the resolver also reads the commit the live site was built
# from (commit_sha in its catalog.json) and refuses any candidate that does
# not descend from it. Rerunning deployed B can then never publish older A.
#
# Inputs (environment):
#   REPOSITORY     owner/repo
#   GH_TOKEN       token with actions: read, to list successful quality runs
#   CHECKED_SHAS   optional newline-separated checked commits (skips the API)
#   MAIN_SHA       optional tip of main, present locally (skips the fetch)
#   MAX_COMMITS    how far back to look on main (default 200)
#   CHECKOUT       check out the chosen revision, detached (default true)
#   DEPLOYED_SHA   optional commit the live site was built from; empty means
#                  nothing is deployed yet (skips reading the live catalog)
#   SITE_CATALOG_URL  live catalog to read commit_sha from (default the
#                  production catalog.json); 404 means nothing deployed yet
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
SITE_CATALOG_URL="${SITE_CATALOG_URL:-https://lgtm-hq.github.io/ai-skills/catalog.json}"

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

# The commit the live site was built from: the floor no deployment goes below.
if [[ -n "${DEPLOYED_SHA+set}" ]]; then
  deployed="${DEPLOYED_SHA}"
else
  body="$(mktemp)"
  status="$(curl --silent --show-error --location --max-time 30 --output "${body}" \
    --write-out '%{http_code}' "${SITE_CATALOG_URL}")" ||
    fail "could not read the deployed catalog at ${SITE_CATALOG_URL}"
  case "${status}" in
  200)
    deployed="$(sed -n 's/^[[:space:]]*"commit_sha":[[:space:]]*"\([0-9a-f]\{40\}\)".*/\1/p' \
      "${body}" | head -n 1)"
    [[ -n "${deployed}" ]] || fail "the deployed catalog has no commit_sha"
    ;;
  404) deployed="" ;;
  *) fail "reading ${SITE_CATALOG_URL} returned HTTP ${status}" ;;
  esac
  rm -f "${body}"
fi
if [[ -n "${deployed}" ]]; then
  [[ "${deployed}" =~ ^[0-9a-f]{40}$ ]] || fail "deployed commit is not a full SHA: ${deployed}"
  git cat-file -e "${deployed}^{commit}" 2>/dev/null ||
    fail "the deployed commit ${deployed} is not in this repository's history"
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

if [[ -n "${deployed}" ]] && ! git merge-base --is-ancestor "${deployed}" "${chosen}"; then
  echo "deploy=false" >>"${GITHUB_OUTPUT}"
  echo "::notice title=Pages deploy skipped::${chosen} is older than the deployed ${deployed};" \
    "the newest checked commit does not descend from the live site"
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
