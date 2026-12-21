#!/usr/bin/env bash
# Test the PR's native package and launcher against the matching signed catalog.
set -euo pipefail
export TAG
TAG="v$(uv version --short)"
bash scripts/ci/npm/build_runtime.sh native
bash scripts/ci/npm/build_runtime.sh launcher
assets="$(mktemp -d dist/runtime-test.XXXXXX)"
trap 'rm -rf "$assets"' EXIT
cp dist/runtime/ai-skills-*.tgz dist/runtime/launcher.tgz "$assets/"
curl --fail --location --silent --show-error --retry 3 \
  "https://github.com/$GITHUB_REPOSITORY/releases/download/$TAG/catalog.tgz" \
  --output "$assets/catalog.tgz"
tar -xzf "$assets/catalog.tgz" -C "$assets" --strip-components=1
bun npm/ai-skills/scripts/test-distribution.ts "$assets" --native --https
