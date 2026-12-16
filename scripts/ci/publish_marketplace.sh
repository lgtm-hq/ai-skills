#!/usr/bin/env bash
# The target is a separate generated repository. Never update a source branch.
set -euo pipefail
: "${MARKETPLACE_REPOSITORY:?configure the generated marketplace owner/repo}"
: "${MARKETPLACE_TOKEN:?missing write token scoped to the marketplace}"
[[ "$MARKETPLACE_REPOSITORY" =~ ^[a-zA-Z0-9_.-]+/[a-zA-Z0-9_.-]+$ ]]
[[ "${MARKETPLACE_REPOSITORY,,}" != "${GITHUB_REPOSITORY,,}" ]]
cd dist/publish/git
git init -b marketplace
git config user.name 'github-actions[bot]'
git config user.email '41898282+github-actions[bot]@users.noreply.github.com'
git remote add origin "https://github.com/$MARKETPLACE_REPOSITORY.git"
auth="$(printf 'x-access-token:%s' "$MARKETPLACE_TOKEN" | base64 -w0)"
echo "::add-mask::$auth"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=http.https://github.com/.extraheader
export GIT_CONFIG_VALUE_0="AUTHORIZATION: basic $auth"
if [[ -n "$(git ls-remote --heads origin refs/heads/marketplace)" ]]; then
  git fetch --no-tags --depth=1 origin refs/heads/marketplace
  git reset --soft FETCH_HEAD
fi
git -c core.autocrlf=false add --force --all .
git commit -m "Publish generated marketplace $TAG"
git tag "$TAG"
git push --atomic origin HEAD:refs/heads/marketplace "refs/tags/$TAG"
