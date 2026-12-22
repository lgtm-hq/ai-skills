#!/usr/bin/env bash
# Release consumers only read the published generation and checked-out lock.
set -euo pipefail
: "${TAG:?release tag required}"
[[ "$TAG" =~ ^v[0-9]+\.[0-9]+\.[0-9]+(-[a-zA-Z0-9.-]+)?$ ]] || exit 2
export _AI_SKILLS_JS_RUNTIME
_AI_SKILLS_JS_RUNTIME="$(command -v bun)"
export _AI_SKILLS_VERIFIER="$PWD/npm/ai-skills/lib/verify-artifact.ts"
(cd npm/ai-skills && bun install --ignore-scripts --frozen-lockfile)
assets="dist/releases/$TAG"

publish() {
  uv run --locked ai-skills-engine publish --transport "$1" --from-release "$TAG" \
    --assets "$assets"
}

pack_catalog() {
  (cd dist/publish/npm && bun pm pack --filename ../catalog.tgz)
}

case "$1" in
stage)
  assets=dist/artifacts
  for file in "$assets"/*.tgz "$assets"/index.json "$assets"/LICENSE "$assets"/NOTICE.md "$assets"/ai-skills.yaml; do
    (cd "$assets" && sha256sum "${file##*/}") >"$file.sha256"
    cp "$BUNDLE" "$file.sigstore.json"
  done
  for file in "$assets"/*.tar; do
    cp "$BUNDLE" "$file.sigstore.json"
  done
  publish release-asset
  publish npm
  pack_catalog
  cp dist/publish/catalog.tgz "$assets/"
  cp dist/publish/release-asset/SHA256SUMS "$assets/"
  (cd "$assets" && sha256sum catalog.tgz >>SHA256SUMS)
  ;;
parity)
  bun npm/ai-skills/scripts/test-distribution.ts "$assets" --parity
  ;;
npm | git | file)
  gh release download "$TAG" --dir "$assets" --pattern '*.tar*' --pattern '*.tgz*' \
    --pattern 'index.json*' --pattern 'LICENSE*' --pattern 'NOTICE.md*' --pattern 'ai-skills.yaml*'
  publish "$1"
  if [[ "$1" == npm ]]; then
    pack_catalog
    publish file
  fi
  ;;
*)
  exit 2
  ;;
esac
