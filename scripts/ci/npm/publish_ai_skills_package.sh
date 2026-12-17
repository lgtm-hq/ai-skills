#!/usr/bin/env bash
# Only the trusted publication step needs npm's OIDC/provenance implementation.
# Safe to rerun: a version already on the registry with identical bytes is
# skipped, a different one stops the run, and nothing is ever overwritten.
set -euo pipefail
: "${NPM_REGISTRY:?registry URL required}"
: "${TAG:?release tag required}"
version="${TAG#v}"
dist_tag="${NPM_DIST_TAG:-latest}"
targets=(darwin-arm64 darwin-x64 linux-arm64 linux-x64 windows-x64)
archives=(dist/publish/catalog.tgz)
for target in "${targets[@]}"; do
  archives+=("dist/publish/file/ai-skills-$target.tgz")
done
archives+=(dist/publish/file/launcher.tgz)

# Validate the entire set before the first irreversible registry write.
names=()
for archive in "${archives[@]}"; do
  file="${archive##*/}"
  manifest="$(tar -xOzf "$archive" package/package.json)"
  jq -e --arg version "$version" --arg file "$file" '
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
     end)' <<<"$manifest" >/dev/null
  names+=("$(jq -r .name <<<"$manifest")")
done

[[ "${LIVE:-0}" == 1 ]] || exit 0

# Print the registry's dist digests for a spec, nothing if it is not published.
# Any failure other than npm's E404 is fatal: an unknown state is not "absent".
registry_digests() {
  local spec="$1" out rc=0 err
  err="$(mktemp)"
  out="$(npm view "$spec" dist.integrity dist.shasum --json --registry "$NPM_REGISTRY" 2>"$err")" || rc=$?
  if ((rc == 0)); then
    rm -f "$err"
    # Older npm clients report a missing version of an existing package as
    # empty output; npm 11 reports E404 instead.
    [[ -z "${out//[[:space:]]/}" ]] && return 0
    jq -ce '{integrity: ."dist.integrity", shasum: ."dist.shasum"}
      | select((.integrity | type) == "string" and (.shasum | type) == "string")' \
      <<<"$out" || {
        echo "::error::unexpected npm view output for $spec: $out" >&2
        return 1
      }
    return 0
  fi
  if jq -e '.error.code == "E404"' <<<"$out" >/dev/null 2>&1; then
    rm -f "$err"
    return 0
  fi
  cat "$err" >&2
  rm -f "$err"
  echo "::error::registry lookup failed for $spec (exit $rc); refusing to publish" >&2
  return 1
}

publish_flags=(--access public --tag "$dist_tag" --registry "$NPM_REGISTRY" --provenance --ignore-scripts)
for i in "${!archives[@]}"; do
  archive="${archives[$i]}"
  spec="${names[$i]}@$version"
  remote="$(registry_digests "$spec")"
  if [[ -z "$remote" ]]; then
    npm publish "$archive" "${publish_flags[@]}"
    continue
  fi
  integrity="sha512-$(openssl dgst -sha512 -binary "$archive" | openssl base64 -A)"
  shasum="$(openssl dgst -sha1 -r "$archive" | cut -d' ' -f1)"
  if jq -e --arg integrity "$integrity" --arg shasum "$shasum" \
    '.integrity == $integrity and .shasum == $shasum' <<<"$remote" >/dev/null; then
    echo "already published, identical: $spec"
    continue
  fi
  echo "::error::$spec is already published with different contents;" \
    "registry $(jq -r '"integrity=\(.integrity) shasum=\(.shasum)"' <<<"$remote")," \
    "local integrity=$integrity shasum=$shasum" >&2
  exit 1
done

# The registry can lag behind a publish; confirm the whole set before success.
attempts="${NPM_VERIFY_ATTEMPTS:-6}"
delay="${NPM_VERIFY_DELAY:-10}"
pending=("${names[@]}")
for ((attempt = 1; ; attempt++)); do
  missing=()
  for name in "${pending[@]}"; do
    out="$(npm view "$name@$version" version dist-tags dist.attestations.provenance.predicateType \
      --json --registry "$NPM_REGISTRY" 2>/dev/null)" || out=""
    jq -e --arg version "$version" --arg tag "$dist_tag" '
      .version == $version and .["dist-tags"][$tag] == $version and
      (.["dist.attestations.provenance.predicateType"] | type == "string" and startswith("https://slsa.dev/provenance/"))' \
      <<<"$out" >/dev/null 2>&1 || missing+=("$name")
  done
  if ((${#missing[@]} == 0)); then
    echo "verified ${#names[@]} packages at $version on dist-tag $dist_tag with provenance"
    exit 0
  fi
  if ((attempt >= attempts)); then
    echo "::error::not on the registry at $version (dist-tag $dist_tag, with provenance)" \
      "after $attempts checks: ${missing[*]}" >&2
    exit 1
  fi
  echo "waiting for the registry (check $attempt/$attempts): ${missing[*]}"
  sleep $((delay * attempt))
  pending=("${missing[@]}")
done
