#!/usr/bin/env bash
# Release a single immutable generation. The attestation action runs between
# build and upload and emits one multi-subject bundle for every transport.
set -euo pipefail

case "${1:-}" in
build)
  uv sync --locked
  uv run ai-skills-engine lock --fetch
  uv run ai-skills-engine lock --check --inputs-only
  # build checks the entire regenerated lock. A full lock --check would
  # unnecessarily build the same artifacts a second time.
  uv run ai-skills-engine build
  ;;
assemble)
  cp LICENSE NOTICE.md ai-skills.yaml dist/runtime/*.tgz dist/artifacts/
  ;;
upload)
  : "${BUNDLE:?missing provenance bundle}"
  : "${TAG:?missing release tag}"
  assets=()
  for tar in dist/artifacts/*.tar; do
    name="${tar##*/}"
    digest="$(sha256sum "$tar" | cut -d ' ' -f1)"
    printf '%s  %s\n' "$digest" "$name" | cmp - "$tar.sha256"
    jq -e --arg name "$name" --arg digest "sha256:$digest" '
        [.packages[] | select((.id | sub("/"; "--")) + ".tar" == $name)
         | .artifactDigest] == [$digest]' ai-skills.lock >/dev/null
    jq -e --arg name "$name" --arg digest "$digest" '
        .dsseEnvelope.payload | @base64d | fromjson |
        [.subject[] | select(.name == $name) | .digest.sha256] == [$digest]
      ' "$BUNDLE" >/dev/null
    gh attestation verify "$tar" -R "$GITHUB_REPOSITORY" --bundle "$BUNDLE" \
      --signer-workflow "$GITHUB_REPOSITORY/.github/workflows/release-artifact.yml" \
      --source-ref "refs/tags/$TAG"
    cp "$BUNDLE" "$tar.sigstore.json"
    assets+=("$tar" "$tar.sha256" "$tar.sigstore.json")
  done
  # Publish the discovery index only after all referenced files are available.
  jq -se '
      (.[0] | type == "object" and (.packages | type == "array")) and
      ([.[0].packages[].id] | sort) == ([.[1].packages[].id] | sort)
    ' dist/artifacts/index.json ai-skills.lock >/dev/null
  assets+=(dist/artifacts/index.json)
  jq -e --argjson count "${#assets[@]}" '
      (.packages | length) * 3 + 1 == $count' ai-skills.lock >/dev/null
  if [[ -f dist/artifacts/SHA256SUMS ]]; then
    (cd dist/artifacts && sha256sum --check SHA256SUMS)
    assets=(dist/artifacts/*.tar* dist/artifacts/*.tgz* dist/artifacts/LICENSE*
      dist/artifacts/NOTICE.md* dist/artifacts/ai-skills.yaml* dist/artifacts/SHA256SUMS
      dist/artifacts/index.json.* dist/artifacts/index.json)
  fi
  # Reject a partial previous generation before uploading anything. The
  # no-clobber uploader still guards against a concurrent writer after this check.
  gh release view "$TAG" --json assets | jq -e --args '
      [.assets[].name | select(. as $name | $ARGS.positional | index($name))] |
      if length == 0 then true
      else error("release assets already exist: " + join(", ")) end
    ' "${assets[@]##*/}" >/dev/null
  for asset in "${assets[@]}"; do
    ASSET="$asset" bash scripts/upload-release-asset.sh
  done
  ;;
refresh-root)
  # gh verifies TUF metadata. Ship only the public root by default.
  root=npm/ai-skills/data/trusted_root.json
  gh attestation trusted-root | jq -se '
      map(select(any(.tlogs[]?; .baseUrl == "https://rekor.sigstore.dev"))) |
      if length == 1 then .[0] else error("missing or ambiguous public root") end
    ' >"$root.tmp"
  mv "$root.tmp" "$root"
  ;;
*)
  echo 'usage: release_artifact.sh build|assemble|upload|refresh-root' >&2
  exit 2
  ;;
esac
