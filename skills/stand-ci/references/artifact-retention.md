# Artifact-only fleet cleanup

Use `../scripts/prune_artifacts.py` for an explicitly authorized storage cleanup.
It uses Python 3.11+ and the existing `gh` login for reads. All `lgtm-hq` deletions
go through `lgtm-ai` from a checkout with the matching canonical origin. Bot
authentication failures stop the write pass; personal credentials are never a
fallback.

## Policy and boundaries

- Ordinary artifacts become eligible after seven days. The helper deletes only
  individual Actions artifacts, never runs, logs, checks, release assets, package
  versions, caches, or deployments.
- Preserve the newest artifact of each `lintro-review-state-*` name, configured
  artifact IDs, configured evidence patterns, and artifacts from the latest
  successful runs of configured native-build workflows.
- Refresh the originating run and the repository's most recent 100 deployment
  records immediately before each deletion. Preserve non-completed runs and
  deployment SHAs. Audits perform the same read-only checks and list the next
  bounded batch of proposed deletions and preservation reasons.
- Register reviewed ordinary CI workflow paths in `ephemeral_workflows` for
  each repository. Unknown workflows are preserved; names such as `ship.yml`
  cannot bypass release protection. `preserve_workflows` explicitly protects
  publishing workflows regardless of their names.
- Preserve release/tag and publishing workflows by default. Allow old successful
  release staging to expire only for repositories with an explicit expected
  release asset set, after all expected nonempty files are published. Retain the
  three most recent releases' staging even when publishing has succeeded.
- Inventory every page before mutation, use a process lock, space writes at least
  one second apart, and allow at most 450 successful deletions in a rolling hour.
  A large existing backlog drains over multiple passes. Rate-limit or auth errors
  end the pass; a subsequent scheduled pass inventories again.
- New repositories under the configured owners are discovered each pass. A
  genuine checkout is created without a working-tree checkout when bot routing
  needs a context for a newly discovered `lgtm-hq` repository.
- Explicitly short upload expiration can remove an artifact before a preservation
  rule acts. Keep recovery/evidence uploads long enough, or publish them to their
  durable destination. This tool cannot extend GitHub's artifact expiration.

## Configuration

Keep machine paths in an untracked JSON file, not in this skill:

```json
{
  "owners": ["example-user", "lgtm-hq"],
  "retention_days": 7,
  "max_deletions_per_hour": 450,
  "preserve_patterns": ["*evidence*", "*proof*", "*observation*"],
  "preserve_ids": {},
  "ephemeral_workflows": {
    "example-user/native-plugin": [".github/workflows/validate.yml"]
  },
  "preserve_workflows": {
    "example-user/native-plugin": [".github/workflows/ship.yml"]
  },
  "successful_runs": {
    "example-user/native-plugin": {"workflow": "validate.yml", "count": 3}
  },
  "release_required_assets": {
    "example-user/native-tool": ["tool-{version}.whl", "SHA256SUMS"]
  },
  "contexts": {"lgtm-hq/example": "/absolute/path/to/checkout"}
}
```

Run an audit, inspect the JSON report and exceptions, then apply within the
user-authorized scope:

```sh
python3 prune_artifacts.py --config /path/to/config.json \
  --state-directory /path/to/state
python3 prune_artifacts.py --config /path/to/config.json \
  --state-directory /path/to/state --apply
```

The state directory holds `latest-audit.json`, `latest-apply.json`, and an
append-only `deletions.jsonl` ledger with artifact IDs, originating runs, SHAs,
sizes, and timestamps. Reports include proposed artifact IDs, names, originating
runs, preservation reasons, and the number of unvalidated candidates. Each pass
validates at most 2,000 candidates by default (`max_validations_per_sweep`), so
large inventories do not exhaust the read API quota. Failed repository
inventories are reported and skipped. New repositories are discovered
automatically, but unknown workflow paths remain protected until reviewed and
classified; new ordinary uploads should already set `retention-days: 7`.
Apply passes persist a stable queue position in `progress.json` per owner/repo
scope and wrap around after reaching the end. Protected files therefore cannot
permanently block eligible files later in the queue. Audits read that position
without advancing it. Deleting a previously inspected artifact does not reset
progress.

For ongoing enforcement, run the apply command hourly using the machine's
scheduler, with authenticated CLI access and the correct PATH. Verify an actual
scheduled invocation. A local scheduler only operates while its host is awake;
move the same command to an always-on trusted host if continuous enforcement is
needed. Avoid putting private keys or personal tokens into the config or logs.

Keep GitHub's broader history-retention setting at 90 days. Artifact deletion
stops future storage accrual; it does not erase the billing meter's past usage.
