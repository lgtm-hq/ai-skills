#!/usr/bin/env python3
"""Prune ephemeral Actions artifacts without deleting runs, checks, or logs.

Run with --config and --state-directory; mutations additionally require --apply.
Configuration and operating instructions are in references/artifact-retention.md.
Only Python's standard library and the authenticated GitHub CLI are required.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import fcntl
import fnmatch
import json
import math
import os
import subprocess  # nosec B404 - explicit CLI arguments only; never a shell.
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any


def command(arguments: list[str], cwd: Path | None = None) -> str:
    """Execute explicit arguments without a shell or logging credentials."""
    result = subprocess.run(  # nosec B603 - fixed CLI commands, no shell.
        arguments,
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"Command failed: {arguments[0]}")
    return result.stdout


def api(endpoint: str) -> Any:
    """Read a GitHub REST resource using the existing human CLI authentication."""
    return json.loads(command(["gh", "api", endpoint]))


def pages(endpoint: str, key: str | None = None) -> list[dict[str, Any]]:
    """Read every page before mutation, avoiding deletion-induced page shifting."""
    separator = "&" if "?" in endpoint else "?"
    if key == "artifacts":
        url = f"{endpoint}{separator}per_page=100"
        first = api(url)
        urls = [
            f"{url}&page={page}"
            for page in range(2, math.ceil(first["total_count"] / 100) + 1)
        ]
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            remaining = list(pool.map(api, urls))
        artifacts = [a for page in [first, *remaining] for a in page["artifacts"]]
        return list({a["id"]: a for a in artifacts}.values())
    results = json.loads(
        command(
            [
                "gh",
                "api",
                f"{endpoint}{separator}per_page=100",
                "--paginate",
                "--slurp",
            ]
        )
    )
    return [item for page in results for item in (page[key] if key else page)]


def instant(value: str) -> datetime:
    """Parse an ISO timestamp into an aware UTC datetime."""
    return datetime.fromisoformat(value).astimezone(UTC)


def candidates(
    artifacts: list[dict[str, Any]],
    *,
    cutoff: datetime,
    preserve_ids: set[int],
    preserve_patterns: list[str],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Select old artifacts while retaining explicit exceptions and review state."""
    latest_state: dict[str, int] = {}
    for artifact in sorted(artifacts, key=lambda a: a["created_at"], reverse=True):
        if artifact["name"].startswith("lintro-review-state-"):
            latest_state.setdefault(artifact["name"], artifact["id"])
    state_ids = set(latest_state.values())
    retained: Counter[str] = Counter()
    selected = []
    for artifact in artifacts:
        reason = ""
        if artifact["expired"] or instant(artifact["created_at"]) >= cutoff:
            reason = "recent-or-expired"
        elif artifact["id"] in preserve_ids:
            reason = "pinned"
        elif artifact["id"] in state_ids:
            reason = "latest-review-state"
        elif any(fnmatch.fnmatchcase(artifact["name"], p) for p in preserve_patterns):
            reason = "evidence-exception"
        elif not artifact.get("workflow_run"):
            reason = "unknown-origin"
        if reason:
            retained[reason] += 1
        else:
            selected.append(artifact)
    return selected, dict(retained)


def release_is_protected(
    run: dict[str, Any],
    *,
    tags: set[str],
    published: set[str],
    recent: set[str],
) -> bool:
    """Keep release staging until publishing succeeds, plus recent rollback tags."""
    branch = run.get("head_branch", "")
    workflow = str(run.get("path", "")).casefold()
    is_release = (
        run.get("event") == "release"
        or branch in tags
        or "publish" in workflow
        or "release" in workflow
    )
    return bool(
        is_release
        and (
            branch in recent
            or branch not in published
            or run.get("conclusion") != "success"
        )
    )


def published_tags(
    releases: list[dict[str, Any]],
    required_assets: list[str],
) -> set[str]:
    """Authorize staging cleanup only for explicitly verified release asset sets."""
    if not required_assets:
        return set()
    result = set()
    for release in releases:
        version = release["tag_name"].removeprefix("v")
        expected = {name.format(version=version) for name in required_assets}
        available = {asset["name"] for asset in release["assets"] if asset["size"] > 0}
        if not release["draft"] and release["published_at"] and expected <= available:
            result.add(release["tag_name"])
    return result


def inventory(repo: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """Snapshot one repository and resolve preservation rules before deleting."""
    slug = repo["full_name"]
    prefix = f"repos/{slug}"
    artifacts = pages(f"{prefix}/actions/artifacts", "artifacts")
    preserve_ids = set(config.get("preserve_ids", {}).get(slug, []))
    rollback = config.get("successful_runs", {}).get(slug)
    if rollback:
        runs = api(
            f"{prefix}/actions/workflows/{rollback['workflow']}/runs"
            f"?branch={repo['default_branch']}&status=success&per_page={rollback['count']}"
        )["workflow_runs"]
        run_ids = {run["id"] for run in runs}
        preserve_ids.update(
            a["id"] for a in artifacts if a.get("workflow_run", {}).get("id") in run_ids
        )
    selected, retained = candidates(
        artifacts,
        cutoff=datetime.now(UTC) - timedelta(days=config["retention_days"]),
        preserve_ids=preserve_ids,
        preserve_patterns=config.get("preserve_patterns", []),
    )
    if not selected:
        return {
            "repo": repo,
            "artifacts": artifacts,
            "selected": [],
            "retained": retained,
        }
    releases = pages(f"{prefix}/releases")
    published_releases = sorted(
        (r for r in releases if not r["draft"] and r["assets"]),
        key=lambda r: r["published_at"] or "",
        reverse=True,
    )
    return {
        "repo": repo,
        "artifacts": artifacts,
        "selected": selected,
        "retained": retained,
        "tags": {t["name"] for t in pages(f"{prefix}/tags")},
        "published": published_tags(
            releases,
            config.get("release_required_assets", {}).get(slug, []),
        ),
        "recent": {r["tag_name"] for r in published_releases[:3]},
        # Conservatively keep artifacts for the last 100 deployment records,
        # including records whose status has not yet been resolved.
        "deployments": {d["sha"] for d in api(f"{prefix}/deployments?per_page=100")},
    }


def bot_context(slug: str, config: dict[str, Any], state: Path) -> Path:
    """Resolve a genuine checkout for scoped lgtm-ai credentials; never fake origin."""
    context = Path(config.get("contexts", {}).get(slug, state / "contexts" / slug))
    if not context.exists():
        context.parent.mkdir(parents=True, exist_ok=True)
        command(
            [
                "git",
                "clone",
                "--filter=blob:none",
                "--depth=1",
                "--no-checkout",
                f"https://github.com/{slug}.git",
                str(context),
            ]
        )
    remote = command(["git", "remote", "get-url", "origin"], cwd=context).strip()
    if remote.removesuffix(".git") not in (
        f"https://github.com/{slug}",
        f"git@github.com:{slug}",
    ):
        raise RuntimeError(f"Canonical origin mismatch for {slug}")
    command(["lgtm-ai", "doctor", "--quiet"], cwd=context)
    return context


def delete_artifact(slug: str, artifact_id: int, context: Path | None) -> None:
    """Delete exactly one artifact, using the bot for lgtm-hq writes."""
    arguments = [
        "gh",
        "api",
        "--method",
        "DELETE",
        f"repos/{slug}/actions/artifacts/{artifact_id}",
    ]
    if slug.split("/")[0].casefold() == "lgtm-hq":
        if context is None:
            raise RuntimeError("lgtm-hq writes require a verified bot context")
        arguments.insert(0, "lgtm-ai")
    command(arguments, cwd=context)


def preservation_reason(
    run: dict[str, Any],
    snapshot: dict[str, Any],
    config: dict[str, Any],
) -> str | None:
    """Require explicit workflow classification or verified release publication."""
    slug = snapshot["repo"]["full_name"]
    workflow = str(run.get("path", "")).split("@", maxsplit=1)[0]
    if run["status"] != "completed":
        return "active-run"
    if workflow in config.get("preserve_workflows", {}).get(slug, []):
        return "protected-workflow"
    if release_is_protected(
        run,
        tags=snapshot["tags"],
        published=snapshot["published"],
        recent=snapshot["recent"],
    ):
        return "release-recovery"
    verified_release = (
        run.get("head_branch") in snapshot["published"]
        and run.get("conclusion") == "success"
    )
    if not verified_release and workflow not in config.get(
        "ephemeral_workflows", {}
    ).get(slug, []):
        return "unclassified-workflow"
    return None


def validate_artifact(
    snapshot: dict[str, Any],
    artifact: dict[str, Any],
    config: dict[str, Any],
) -> tuple[dict[str, Any], str | None]:
    """Read current run, deployment, and publication state near each deletion."""
    slug = snapshot["repo"]["full_name"]
    run = api(f"repos/{slug}/actions/runs/{artifact['workflow_run']['id']}")
    reason = preservation_reason(run, snapshot, config)
    if reason:
        return run, reason
    deployments = api(f"repos/{slug}/deployments?per_page=100")
    if run["head_sha"] in {deployment["sha"] for deployment in deployments}:
        return run, "deployment"
    branch = run.get("head_branch")
    if branch in snapshot["published"]:
        release = api(f"repos/{slug}/releases/tags/{branch}")
        required = config.get("release_required_assets", {}).get(slug, [])
        if branch not in published_tags([release], required):
            return run, "publication-changed"
    return run, None


def queue_key(pair: tuple[dict[str, Any], dict[str, Any]]) -> tuple[bool, int, int]:
    """Order private artifacts first, then larger files, with a stable ID tie-break."""
    snapshot, artifact = pair
    return not snapshot["repo"]["private"], -artifact["size_in_bytes"], artifact["id"]


def sweep(config: dict[str, Any], state: Path, *, apply: bool) -> dict[str, Any]:
    """Discover owned repositories, snapshot artifacts, and apply a bounded plan."""
    repositories: list[dict[str, Any]] = []
    for owner in config["owners"]:
        owner_type = api(f"users/{owner}")["type"]
        if owner_type == "Organization":
            listed = pages(f"orgs/{owner}/repos?type=owner")
        else:
            listed = pages("user/repos?affiliation=owner")
        repositories.extend(
            r for r in listed if r["owner"]["login"].casefold() == owner.casefold()
        )
    snapshots = []
    errors = []
    if config.get("repositories"):
        repositories = [
            r for r in repositories if r["full_name"] in config["repositories"]
        ]
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(inventory, repo, config): repo for repo in repositories}
        for future in concurrent.futures.as_completed(futures):
            try:
                snapshots.append(future.result())
            except (
                RuntimeError,
                ValueError,
                KeyError,
                OSError,
                subprocess.SubprocessError,
            ) as error:
                errors.append(
                    {"repo": futures[future]["full_name"], "error": str(error)}
                )
    report: dict[str, Any] = {
        "started_at": datetime.now(UTC).isoformat(),
        "apply": apply,
        "repositories_discovered": len(repositories),
        "errors": errors,
        "repositories": [
            {
                "name": s["repo"]["full_name"],
                "artifacts": len(s["artifacts"]),
                "bytes": sum(a["size_in_bytes"] for a in s["artifacts"]),
                "candidates": len(s["selected"]),
                "retained": s["retained"],
            }
            for s in snapshots
        ],
        "deleted_count": 0,
        "deleted_bytes": 0,
        "protected_during_validation": 0,
        "proposed_deletions": [],
        "preserved_artifacts": [],
    }
    queue = [
        (s, a) for s in snapshots for a in s["selected"] if not s["repo"]["archived"]
    ]
    queue.sort(key=queue_key)
    progress_path = state / "progress.json"
    progress = json.loads(progress_path.read_text()) if progress_path.exists() else {}
    scope = json.dumps(
        {
            "owners": sorted(config["owners"]),
            "repositories": sorted(config.get("repositories", [])),
        },
        sort_keys=True,
    )
    if scope in progress:
        anchor = tuple(progress[scope])
        position = next(
            (i for i, pair in enumerate(queue) if queue_key(pair) > anchor), len(queue)
        )
        queue = queue[position:] + queue[:position]
    report["candidate_count"] = len(queue)
    report["candidate_bytes"] = sum(a["size_in_bytes"] for _, a in queue)
    ledger_path = state / "deletions.jsonl"
    ledger = (
        [json.loads(line) for line in ledger_path.read_text().splitlines()]
        if ledger_path.exists()
        else []
    )
    hour_ago = datetime.now(UTC) - timedelta(hours=1)
    allowance = max(
        0,
        config.get("max_deletions_per_hour", 450)
        - sum(instant(entry["deleted_at"]) > hour_ago for entry in ledger),
    )
    if not apply:
        allowance = config.get("max_deletions_per_hour", 450)
    contexts: dict[str, Path] = {}
    last_write = 0.0
    inspected = 0
    last_checked_key = None
    for snapshot, artifact in queue:
        if len(report["proposed_deletions"]) >= allowance or inspected >= config.get(
            "max_validations_per_sweep", 2000
        ):
            break
        slug = snapshot["repo"]["full_name"]
        run_id = artifact["workflow_run"]["id"]
        try:
            if (
                apply
                and slug.split("/")[0].casefold() == "lgtm-hq"
                and slug not in contexts
            ):
                contexts[slug] = bot_context(slug, config, state)
            if apply:
                time.sleep(max(0.0, 1.0 - (time.monotonic() - last_write)))
            inspected += 1
            run, reason = validate_artifact(snapshot, artifact, config)
            entry = {
                "repository": slug,
                "id": artifact["id"],
                "name": artifact["name"],
                "bytes": artifact["size_in_bytes"],
                "run_id": run_id,
                "head_sha": run["head_sha"],
                "workflow": run.get("path"),
            }
            if reason:
                report["protected_during_validation"] += 1
                report["preserved_artifacts"].append(entry | {"reason": reason})
                last_checked_key = queue_key((snapshot, artifact))
                continue
            report["proposed_deletions"].append(entry)
            if not apply:
                continue
            last_write = time.monotonic()
            delete_artifact(slug, artifact["id"], contexts.get(slug, state))
            entry = entry | {"deleted_at": datetime.now(UTC).isoformat()}
            with ledger_path.open("a") as ledger_file:
                ledger_file.write(json.dumps(entry) + "\n")
            report["deleted_count"] += 1
            report["deleted_bytes"] += artifact["size_in_bytes"]
            last_checked_key = queue_key((snapshot, artifact))
            if report["deleted_count"] % 25 == 0:
                print(
                    json.dumps(
                        {
                            "deleted_count": report["deleted_count"],
                            "deleted_bytes": report["deleted_bytes"],
                        }
                    ),
                    flush=True,
                )
        except (
            RuntimeError,
            ValueError,
            KeyError,
            OSError,
            subprocess.SubprocessError,
        ) as error:
            # Stop the write pass on any failure, including rate limits or bot auth.
            # The next scheduled pass inventories again. Never switch identities.
            report["errors"].append({"repo": slug, "error": str(error)})
            break
    if apply and last_checked_key is not None:
        progress[scope] = list(last_checked_key)
        temporary_progress = state / "progress.tmp"
        temporary_progress.write_text(json.dumps(progress) + "\n")
        temporary_progress.replace(progress_path)
    report["unvalidated_candidates"] = len(queue) - inspected
    report["finished_at"] = datetime.now(UTC).isoformat()
    return report


def main() -> int:
    """Run one locked audit or cleanup pass and save an inspectable JSON report."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--state-directory", required=True, type=Path)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    config = json.loads(args.config.read_text())
    if not 1 <= config["retention_days"] <= 90:
        parser.error("retention_days must be between 1 and 90")
    if not 1 <= config.get("max_deletions_per_hour", 450) <= 450:
        parser.error("max_deletions_per_hour must be between 1 and 450")
    # Resolve the existing login once, in memory. Concurrent macOS keychain
    # lookups by each gh subprocess can block a launchd session. lgtm-ai replaces
    # this value with its repository-scoped App token for every bot mutation.
    if not os.environ.get("GH_TOKEN") and not os.environ.get("GITHUB_TOKEN"):
        os.environ["GH_TOKEN"] = command(["gh", "auth", "token"]).strip()
    state = args.state_directory
    state.mkdir(parents=True, exist_ok=True)
    with (state / "sweep.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("A cleanup pass is already running.")
            return 0
        report = sweep(config, state, apply=args.apply)
        temporary = state / "report.tmp"
        temporary.write_text(json.dumps(report, indent=2) + "\n")
        temporary.replace(
            state / ("latest-apply.json" if args.apply else "latest-audit.json")
        )
        print(json.dumps(report), flush=True)
        return int(bool(report["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
