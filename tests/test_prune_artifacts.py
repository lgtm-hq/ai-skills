"""Safety contracts for artifact-only fleet storage maintenance."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

SCRIPT = Path(__file__).parents[1] / "skills/stand-ci/scripts/prune_artifacts.py"
SPEC = importlib.util.spec_from_file_location("prune_artifacts", SCRIPT)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("Cannot load the artifact retention script")
policy = importlib.util.module_from_spec(SPEC)
# Capability resources are author inputs to the package lock. Importing the
# helper for tests must not add interpreter-specific bytecode to that tree.
PREVIOUS_BYTECODE_SETTING = sys.dont_write_bytecode
try:
    sys.dont_write_bytecode = True
    SPEC.loader.exec_module(policy)
finally:
    sys.dont_write_bytecode = PREVIOUS_BYTECODE_SETTING


def artifact(
    artifact_id: int, name: str, created: str = "2026-01-01T00:00:00Z"
) -> dict[str, Any]:
    """Build API-shaped artifact input independent of policy implementation."""
    return {
        "id": artifact_id,
        "name": name,
        "created_at": created,
        "expired": False,
        "workflow_run": {"id": artifact_id},
    }


def test_review_state_evidence_and_pins_survive() -> None:
    """Remove superseded state while keeping the newest state and pinned builds."""
    inputs = [
        artifact(1, "lintro-review-state-pr-10-final"),
        artifact(2, "lintro-review-state-pr-10-final", "2026-01-02T00:00:00Z"),
        artifact(3, "native-build"),
        artifact(4, "experiment-evidence"),
        artifact(5, "coverage", "2026-01-31T00:00:00Z"),
        artifact(6, "old-report"),
    ]
    selected, _ = policy.candidates(
        inputs,
        cutoff=datetime(2026, 1, 25, tzinfo=UTC),
        preserve_ids={3},
        preserve_patterns=["*evidence*"],
    )
    assert_that([a["id"] for a in selected]).contains_only(1, 6)


@pytest.mark.parametrize(
    "event,branch,path,conclusion,published,recent,protected",
    [
        ("push", "main", "ci.yml", "success", set(), set(), False),
        ("push", "v1.0", "publish.yml", "success", {"v1.0"}, set(), False),
        ("push", "v1.0", "publish.yml", "failure", {"v1.0"}, set(), True),
        ("push", "v1.0", "publish.yml", "success", set(), set(), True),
        ("push", "v1.0", "publish.yml", "success", {"v1.0"}, {"v1.0"}, True),
        (
            "workflow_dispatch",
            "main",
            "publish-npm.yml",
            "success",
            {"v1.0"},
            set(),
            True,
        ),
    ],
)
def test_release_staging_preservation(
    event: str,
    branch: str,
    path: str,
    conclusion: str,
    published: set[str],
    recent: set[str],
    protected: bool,
) -> None:
    """Only verified, completed older releases can lose their staging copies."""
    run = {
        "event": event,
        "head_branch": branch,
        "path": path,
        "conclusion": conclusion,
    }
    assert_that(
        policy.release_is_protected(
            run,
            tags={"v1.0"},
            published=published,
            recent=recent,
        )
    ).is_equal_to(protected)


def test_incomplete_release_is_not_verified() -> None:
    """A release with only some of its files must retain recovery artifacts."""
    release = {
        "tag_name": "v1.0",
        "draft": False,
        "published_at": "2026-01-01T00:00:00Z",
        "assets": [{"name": "app-1.0.whl", "size": 500}],
    }
    assert_that(
        policy.published_tags([release], ["app-{version}.whl", "SHA256SUMS"])
    ).is_empty()
    assert_that(policy.published_tags([release], ["app-{version}.whl"])).contains_only(
        "v1.0"
    )
    assert_that(policy.published_tags([release], [])).is_empty()


@pytest.mark.parametrize(
    "remote",
    [
        "https://github.com/lgtm-hq/example",
        "https://github.com/lgtm-hq/example.git",
        "git@github.com:lgtm-hq/example",
        "git@github.com:lgtm-hq/example.git",
    ],
)
def test_bot_context_accepts_canonical_origin_with_optional_git_suffix(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remote: str,
) -> None:
    """Equivalent GitHub clone URLs still require bot identity verification."""
    calls: list[tuple[list[str], Path | None]] = []

    def command(arguments: list[str], cwd: Path | None = None) -> str:
        """Return the origin and record the mandatory credential check."""
        calls.append((arguments, cwd))
        return remote if arguments[0] == "git" else ""

    monkeypatch.setattr(policy, "command", command)
    context = policy.bot_context(
        slug="lgtm-hq/example",
        config={"contexts": {"lgtm-hq/example": str(tmp_path)}},
        state=tmp_path,
    )
    assert_that(context).is_equal_to(tmp_path)
    assert_that(calls[-1]).is_equal_to((["lgtm-ai", "doctor", "--quiet"], tmp_path))


@pytest.mark.parametrize(
    "remote",
    [
        "https://github.com/other/example.git",
        "https://github.com/lgtm-hq/another.git",
        "https://github.com.evil.example/lgtm-hq/example.git",
        "git@evil.example:lgtm-hq/example.git",
        "https://github.com/lgtm-hq/example.git.git",
    ],
)
def test_bot_context_rejects_mismatched_origins_before_credentials(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    remote: str,
) -> None:
    """Suffix normalization cannot change the trusted host or destination repo."""
    calls: list[list[str]] = []

    def command(arguments: list[str], cwd: Path | None = None) -> str:
        """Record origin reads without permitting a bot credential lookup."""
        del cwd
        calls.append(arguments)
        return remote

    monkeypatch.setattr(policy, "command", command)
    with pytest.raises(RuntimeError, match="Canonical origin mismatch"):
        policy.bot_context(
            slug="lgtm-hq/example",
            config={"contexts": {"lgtm-hq/example": str(tmp_path)}},
            state=tmp_path,
        )
    assert_that(calls).is_equal_to([["git", "remote", "get-url", "origin"]])


def test_bot_failure_does_not_fall_back(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An lgtm-ai error must never cause a retry using personal credentials."""
    calls = []

    def fail(arguments: list[str], cwd: Path | None = None) -> str:
        """Record the attempted write and simulate unavailable App authentication."""
        calls.append((arguments, cwd))
        raise RuntimeError("App unavailable")

    monkeypatch.setattr(policy, "command", fail)
    with pytest.raises(RuntimeError, match="App unavailable"):
        policy.delete_artifact("lgtm-hq/example", 42, tmp_path)
    assert_that(len(calls)).is_equal_to(1)
    assert_that(calls[0][0][:2]).is_equal_to(["lgtm-ai", "gh"])
    assert_that(calls[0][0][-1]).is_equal_to(
        "repos/lgtm-hq/example/actions/artifacts/42"
    )


def test_dry_run_validates_and_lists_artifacts_without_writes(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Default operation returns a plan without attempting any write."""
    repo = {
        "full_name": "user/example",
        "owner": {"login": "user"},
        "private": True,
        "archived": False,
    }
    run = {
        "status": "completed",
        "head_sha": "abc",
        "head_branch": "main",
        "event": "push",
        "path": "ci.yml",
    }
    monkeypatch.setattr(
        policy,
        "api",
        lambda endpoint: (
            {"type": "User"}
            if endpoint.startswith("users/")
            else [] if "deployments?" in endpoint else run
        ),
    )
    monkeypatch.setattr(policy, "pages", lambda _: [repo])
    monkeypatch.setattr(
        policy,
        "inventory",
        lambda *_: {
            "repo": repo,
            "artifacts": [artifact(1, "build") | {"size_in_bytes": 100}],
            "selected": [artifact(1, "build") | {"size_in_bytes": 100}],
            "retained": {},
            "tags": set(),
            "published": set(),
            "recent": set(),
        },
    )

    def unexpected(*_args: Any, **_kwargs: Any) -> None:
        """Fail if the audit attempts a mutation."""
        raise AssertionError("Unexpected mutation")

    monkeypatch.setattr(policy, "delete_artifact", unexpected)
    report = policy.sweep(
        {"owners": ["user"], "ephemeral_workflows": {"user/example": ["ci.yml"]}},
        tmp_path,
        apply=False,
    )
    assert_that(report["candidate_count"]).is_equal_to(1)
    assert_that(report["deleted_count"]).is_zero()
    assert_that(report["proposed_deletions"][0]).contains_entry(
        id=1, name="build", run_id=1
    )


@pytest.mark.parametrize(
    "status,deployed,deleted",
    [
        ("completed", False, 1),
        ("in_progress", False, 0),
        ("waiting", False, 0),
        ("completed", True, 0),
    ],
)
def test_apply_checks_active_runs_and_deployment_shas(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    status: str,
    deployed: bool,
    deleted: int,
) -> None:
    """Live validation must retain artifacts needed by active or deployed runs."""
    repo = {
        "full_name": "user/example",
        "owner": {"login": "user"},
        "private": True,
        "archived": False,
    }
    item = artifact(1, "build") | {"size_in_bytes": 100}
    run = {
        "status": status,
        "head_sha": "abc",
        "head_branch": "main",
        "event": "push",
        "path": "ci.yml",
    }
    monkeypatch.setattr(
        policy,
        "api",
        lambda endpoint: (
            {"type": "User"}
            if endpoint.startswith("users/")
            else (
                [{"sha": "abc"}]
                if "deployments?" in endpoint and deployed
                else [] if "deployments?" in endpoint else run
            )
        ),
    )
    monkeypatch.setattr(policy, "pages", lambda _: [repo])
    monkeypatch.setattr(
        policy,
        "inventory",
        lambda *_: {
            "repo": repo,
            "artifacts": [item],
            "selected": [item],
            "retained": {},
            "deployments": {"abc"} if deployed else set(),
            "tags": set(),
            "published": set(),
            "recent": set(),
        },
    )
    calls = []
    monkeypatch.setattr(policy, "delete_artifact", lambda *args: calls.append(args))
    report = policy.sweep(
        {"owners": ["user"], "ephemeral_workflows": {"user/example": ["ci.yml"]}},
        tmp_path,
        apply=True,
    )
    assert_that(report["deleted_count"]).is_equal_to(deleted)
    assert_that(len(calls)).is_equal_to(deleted)
    assert_that(report["errors"]).is_empty()


def test_unknown_publishing_workflow_is_preserved() -> None:
    """An opaque publisher name cannot bypass publication verification."""
    run = {
        "status": "completed",
        "head_sha": "abc",
        "head_branch": "main",
        "event": "push",
        "path": ".github/workflows/ship.yml",
        "conclusion": "failure",
    }
    snapshot = {
        "repo": {"full_name": "user/example"},
        "tags": set(),
        "published": set(),
        "recent": set(),
    }
    reason = policy.preservation_reason(run, snapshot, {})
    assert_that(reason).is_equal_to("unclassified-workflow")
    reason = policy.preservation_reason(
        run, snapshot, {"preserve_workflows": {"user/example": [run["path"]]}}
    )
    assert_that(reason).is_equal_to("protected-workflow")


@pytest.mark.parametrize(
    "change,reason", [("rerun", "active-run"), ("deployment", "deployment")]
)
def test_validation_refreshes_changes_between_artifacts(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    reason: str,
) -> None:
    """A newly started rerun or deployment is checked again for the next artifact."""
    run = {
        "status": "completed",
        "head_sha": "abc",
        "head_branch": "main",
        "event": "push",
        "path": "ci.yml",
    }
    snapshot = {
        "repo": {"full_name": "user/example"},
        "tags": set(),
        "published": set(),
        "recent": set(),
    }
    calls = {"runs": 0, "deployments": 0}

    def read(endpoint: str) -> Any:
        """Return state that changes after the first artifact was validated."""
        if "deployments?" in endpoint:
            calls["deployments"] += 1
            return (
                [{"sha": "abc"}]
                if change == "deployment" and calls["deployments"] > 1
                else []
            )
        calls["runs"] += 1
        return (
            run | {"status": "in_progress"}
            if change == "rerun" and calls["runs"] > 1
            else run
        )

    monkeypatch.setattr(policy, "api", read)
    config = {"ephemeral_workflows": {"user/example": ["ci.yml"]}}
    _, first_reason = policy.validate_artifact(snapshot, artifact(1, "build"), config)
    _, second_reason = policy.validate_artifact(snapshot, artifact(1, "build"), config)
    assert_that(first_reason).is_none()
    assert_that(second_reason).is_equal_to(reason)


def test_protected_prefix_does_not_starve_later_candidates(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A validation cap advances persisted progress past protected artifacts."""
    repo = {
        "full_name": "user/example",
        "owner": {"login": "user"},
        "private": True,
        "archived": False,
    }
    items = [artifact(i, "build") | {"size_in_bytes": 400 - i * 100} for i in (1, 2, 3)]
    snapshot = {
        "repo": repo,
        "artifacts": items,
        "selected": items,
        "retained": {},
        "tags": set(),
        "published": set(),
        "recent": set(),
    }

    def read(endpoint: str) -> Any:
        """Make the largest two artifacts unknown and the final one ordinary CI."""
        if endpoint.startswith("users/"):
            return {"type": "User"}
        if "deployments?" in endpoint:
            return []
        run_id = int(endpoint.rsplit("/", maxsplit=1)[-1])
        return {
            "status": "completed",
            "head_sha": "abc",
            "head_branch": "main",
            "event": "push",
            "path": "ci.yml" if run_id == 3 else "ship.yml",
        }

    monkeypatch.setattr(policy, "api", read)
    monkeypatch.setattr(policy, "pages", lambda _: [repo])
    monkeypatch.setattr(policy, "inventory", lambda *_: snapshot)
    monkeypatch.setattr(policy.time, "sleep", lambda _: None)
    deleted = []
    monkeypatch.setattr(
        policy,
        "delete_artifact",
        lambda _slug, artifact_id, _context: deleted.append(artifact_id),
    )
    config = {
        "owners": ["user"],
        "max_validations_per_sweep": 2,
        "ephemeral_workflows": {"user/example": ["ci.yml"]},
    }
    first = policy.sweep(config, tmp_path, apply=True)
    before_audit = (tmp_path / "progress.json").read_text()
    audit = policy.sweep(config, tmp_path, apply=False)
    assert_that((tmp_path / "progress.json").read_text()).is_equal_to(before_audit)
    assert_that(audit["proposed_deletions"][0]["id"]).is_equal_to(3)
    second = policy.sweep(config, tmp_path, apply=True)
    assert_that(first["deleted_count"]).is_zero()
    assert_that(second["deleted_count"]).is_equal_to(1)
    assert_that(deleted).contains_only(3)
    assert_that(json.loads((tmp_path / "progress.json").read_text())).is_not_empty()
