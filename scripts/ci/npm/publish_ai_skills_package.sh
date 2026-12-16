#!/usr/bin/env bash
# Only the trusted publication step needs npm's OIDC/provenance implementation.
set -euo pipefail
: "${NPM_REGISTRY:?registry URL required}"
: "${TAG:?release tag required}"
targets=(darwin-arm64 darwin-x64 linux-arm64 linux-x64 windows-x64)
archives=(dist/publish/catalog.tgz)
for target in "${targets[@]}"; do
  archives+=("dist/publish/file/ai-skills-$target.tgz")
done
archives+=(dist/publish/file/launcher.tgz)

# Validate the entire set before the first irreversible registry write.
for archive in "${archives[@]}"; do
  file="${archive##*/}"
  tar -xOzf "$archive" package/package.json | jq -e --arg version "${TAG#v}" --arg file "$file" '
    "@lgtm-hq/ai-skills" as $base |
    .version == $version and (has("scripts") | not) and
    (if $file == "launcher.tgz" then
       .name == $base and (.optionalDependencies | length) == 5 and
       all(.optionalDependencies[]; . == $version) and
       .dependencies == {($base + "-artifacts"): $version}
     elif $file == "catalog.tgz" then
       .name == ($base + "-artifacts") and (has("dependencies") | not) and
       (.aiSkills.packages | type == "object" and length > 0)
     else
       .name == ("@lgtm-hq/" + ($file | rtrimstr(".tgz"))) and (has("dependencies") | not)
     end)' >/dev/null
done

if [[ "${LIVE:-0}" == 1 ]]; then
  publish_flags=(--access public --tag "${NPM_DIST_TAG:-latest}" --registry "$NPM_REGISTRY" --provenance --ignore-scripts)
  for archive in "${archives[@]}"; do
    npm publish "$archive" "${publish_flags[@]}"
  done
fi
