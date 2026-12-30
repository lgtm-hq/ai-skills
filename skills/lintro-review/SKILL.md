---
name: lintro-review
description: >-
  AI branch review using lintro's own `lintro review` — a standard local pre-push
  pass alongside the coderabbit and greptile CLIs, and the review of record when
  those are rate-limited or unavailable. Use when asked for a lintro review, an
  interim/fallback AI review, or as part of the default pre-push review set.
---

# Review a branch with Lintro

Run `lintro review` alongside CodeRabbit and Greptile before a push. If either
service is unavailable or rate-limited, use the completed Lintro review and any
other available results. Still triage any GitHub review threads before merging.

## Before running

- Use Bash, Git, jq and uvx. Run from the root of a trusted checkout whose
  changes may be sent to Anthropic. Use released Lintro 0.195.2 or newer for
  Claude Sonnet 5.5 metadata and review provenance.
- Have a trusted secret manager inject `ANTHROPIC_API_KEY` into a temporary
  Bash process running the block below. Never print the key, put its value in
  a command or store it in the repository.
- Inspect `.lintro/review-agents/*.md` for custom instructions and model
  overrides. Stop if a different model could run. Keep `.lintro-cache/`
  private and uncommitted. Review state and raw responses can contain code.
- Confirm the target remote and branch. Set `remote` for a remote other than
  `origin` and `base` to the pull request's target branch without a remote
  prefix. Without a target, use the remote's current default branch.

## Run the review

The check below reads the effective project and user settings with
`lintro config --json`. Stop on any routing conflict or failed check. Never
switch credentials, models or transports to work around an error. Leave the
configuration, Git index and staged and unstaged edits intact.

```bash
(
  set +x
  set -euo pipefail
  : "${ANTHROPIC_API_KEY:?An Anthropic review API key is required}"
  export -n ANTHROPIC_API_KEY
  if [[ -n ${ANTHROPIC_BASE_URL+x} || -n ${ANTHROPIC_AUTH_TOKEN+x} ||
        -n ${ANTHROPIC_CUSTOM_HEADERS+x} ]]; then
    echo "Unexpected Anthropic endpoint, token or headers" >&2
    exit 2
  fi

  remote=${remote:-origin}
  if [[ -z ${base:-} ]]; then
    base=$(git ls-remote --symref -- "$remote" HEAD |
      awk '$1 == "ref:" && $3 == "HEAD" && sub(/^refs\/heads\//, "", $2) { print $2 }')
  fi
  git check-ref-format "refs/heads/$base"
  target="refs/remotes/$remote/$base"
  git check-ref-format "$target"
  git fetch --quiet -- "$remote" "+refs/heads/$base:$target"

  runner=(uvx --no-env-file --from 'lintro[ai]>=0.195.2' lintro)
  export LINTRO_AI_PROVIDER=anthropic LINTRO_AI_MODEL=claude-sonnet-5-5
  export LINTRO_AI_TRANSPORT=api
  "${runner[@]}" config --json | jq -e '
    .ai | has("api_base_url") and .api_base_url == null and
    has("api_key_env") and (.api_key_env == null or .api_key_env == "ANTHROPIC_API_KEY") and
    .fallback_models == [] and .provider == "anthropic" and
    .model == "claude-sonnet-5-5" and .transport == "api"
  ' >/dev/null || { echo "Cannot confirm direct Anthropic routing" >&2; exit 2; }

  export ANTHROPIC_API_KEY
  LINTRO_AI_ENABLED=1 LINTRO_AI_REVIEW=1 \
    "${runner[@]}" review --base "$target" --with-lint \
    --provider anthropic --model claude-sonnet-5-5 --transport api \
    --timeout 600
)
```

Keep the project's review depth and strictness. Use `--full` for a fresh pass
when needed and the extra API cost is acceptable.

## Report the result

Check completion, coverage, provider, model, API transport, verification status
and endpoint (`api.anthropic.com`). If setup failed, no review ran. For Lintro,
exit 0 can include incomplete coverage or a skipped review. Exit 1 can mean
serious findings, no files reviewed or deferred files. Exit 2 means no usable
review. Report failures and skipped stages. Never call a partial pass clean.

Triage findings, fix confirmed problems and explain dismissals. Report the
base and remaining risks without exposing credentials or private diffs.
