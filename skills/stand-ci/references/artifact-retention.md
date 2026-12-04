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
- Check the originating run before deletion. Preserve non-completed runs and
  the SHAs in the repository's most recent 100 deployment records.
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
sizes, and timestamps. Failed repository inventories are reported and skipped.

For ongoing enforcement, run the apply command hourly using the machine's
scheduler, with authenticated CLI access and the correct PATH. Verify an actual
scheduled invocation. A local scheduler only operates while its host is awake;
move the same command to an always-on trusted host if continuous enforcement is
needed. Avoid putting private keys or personal tokens into the config or logs.

Keep GitHub's broader history-retention setting at 90 days. Artifact deletion
stops future storage accrual; it does not erase the billing meter's past usage.
