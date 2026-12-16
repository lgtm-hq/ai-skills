"""Exercise the Pages deploy guard that stops older revisions replacing newer ones."""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs git and the repository's own script with explicit argv
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "ci" / "site" / "deploy-guard.sh"
WORKFLOW = REPO / ".github" / "workflows" / "site-quality.yml"
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git") or "/usr/bin/git"


def git(repo: Path, *args: str) -> str:
    """Run git in a scratch repository and return its trimmed output.

    Args:
        repo: Repository directory.
        *args: Git arguments.

    Returns:
        Standard output without surrounding whitespace.
    """
    result = subprocess.run(  # nosec B603 - fixed git binary and arguments
        [GIT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env={
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.invalid",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.invalid",
        },
    )
    return result.stdout.strip()


def add_commit(repo: Path, path: str, text: str) -> str:
    """Write a file, record it as a new revision and return the revision SHA.

    Args:
        repo: Repository directory.
        path: File to write, relative to the repository.
        text: File contents.

    Returns:
        The new revision SHA.
    """
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    git(repo, "add", "--", path)
    git(repo, "commit", "--quiet", "--no-gpg-sign", "-m", f"change {path}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create a scratch repository whose first revision is a docs change.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The repository directory.
    """
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "--quiet", "--initial-branch=main")
    add_commit(directory, "docs/guide.md", "# Guide\n")
    return directory


def run_guard(
    repo: Path,
    *,
    event: str,
    head: str,
    main: str,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the guard in a repository with a given tip of main.

    Args:
        repo: Repository containing both revisions.
        event: Value for EVENT_NAME.
        head: Value for HEAD_SHA.
        main: Value for MAIN_SHA, the tip of main.

    Returns:
        The completed process and the contents written to GITHUB_OUTPUT.
    """
    output = repo.parent / "output"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(  # nosec B603 - fixed script path and arguments
        [BASH, str(SCRIPT)],
        cwd=repo,
        env={
            "PATH": os.pathsep.join([str(Path(GIT).parent), "/usr/bin", "/bin"]),
            "EVENT_NAME": event,
            "HEAD_SHA": head,
            "MAIN_SHA": main,
            "REPOSITORY": "lgtm-hq/ai-skills",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result, output.read_text(encoding="utf-8")


def test_deploys_the_tip_of_main(repo: Path) -> None:
    """A quality run for the current tip of main deploys.

    Args:
        repo: Scratch repository.
    """
    head = git(repo, "rev-parse", "HEAD")
    result, output = run_guard(repo, event="workflow_run", head=head, main=head)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to("deploy=true\n")


def test_deploys_when_later_commits_leave_site_inputs_alone(repo: Path) -> None:
    """An unrelated follow-up push starts no quality run, so the checked docs deploy.

    Args:
        repo: Scratch repository.
    """
    docs = git(repo, "rev-parse", "HEAD")
    unrelated = add_commit(repo, "src/engine.py", "VALUE = 1\n")
    result, output = run_guard(repo, event="workflow_run", head=docs, main=unrelated)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to("deploy=true\n")
    assert_that(result.stdout).contains("leave the site inputs unchanged")


@pytest.mark.parametrize(
    "path",
    [
        "docs/other.md",
        "apps/site/src/pages/index.astro",
        "bundles.yaml",
        "skills/x/SKILL.md",
    ],
)
def test_skips_when_a_later_commit_changes_the_site(repo: Path, path: str) -> None:
    """A later site change supersedes the older revision; its own run deploys.

    Args:
        repo: Scratch repository.
        path: Site input changed by the later commit.
    """
    docs = git(repo, "rev-parse", "HEAD")
    add_commit(repo, "src/engine.py", "VALUE = 1\n")
    newer = add_commit(repo, path, "changed\n")
    result, output = run_guard(repo, event="workflow_run", head=docs, main=newer)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to("deploy=false\n")
    assert_that(result.stdout).contains("superseded")


def test_skips_a_revision_that_is_not_on_main(repo: Path) -> None:
    """A revision rewritten out of main's history never deploys.

    Args:
        repo: Scratch repository.
    """
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "--quiet", "-b", "side")
    side = add_commit(repo, "docs/side.md", "# Side\n")
    git(repo, "checkout", "--quiet", "main")
    git(repo, "reset", "--quiet", "--hard", base)
    main = add_commit(repo, "src/engine.py", "VALUE = 2\n")
    _, output = run_guard(repo, event="workflow_run", head=side, main=main)
    assert_that(output).is_equal_to("deploy=false\n")


def test_manual_dispatch_always_deploys(repo: Path) -> None:
    """A manual dispatch from main deploys without comparing revisions.

    Args:
        repo: Scratch repository.
    """
    head = git(repo, "rev-parse", "HEAD")
    _, output = run_guard(repo, event="workflow_dispatch", head=head, main="c" * 40)
    assert_that(output).is_equal_to("deploy=true\n")


@pytest.mark.parametrize(("head", "main"), [("abc123", None), (None, "not-a-sha")])
def test_rejects_malformed_revisions(
    repo: Path, head: str | None, main: str | None
) -> None:
    """Short or unreadable SHAs fail closed instead of deploying.

    Args:
        repo: Scratch repository.
        head: HEAD_SHA override, or None for the current revision.
        main: MAIN_SHA override, or None for the current revision.
    """
    current = git(repo, "rev-parse", "HEAD")
    result, output = run_guard(
        repo,
        event="workflow_run",
        head=head or current,
        main=main or current,
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(output).is_empty()


def test_site_inputs_match_the_quality_push_filter() -> None:
    """The guard compares exactly the paths that start a quality run on main."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    triggers = workflow.get("on", workflow.get(True))
    filters = {path.removesuffix("/**") for path in triggers["push"]["paths"]}
    script = SCRIPT.read_text(encoding="utf-8")
    block = script.split("SITE_INPUTS=(", 1)[1].split(")", 1)[0]
    inputs = {line.strip() for line in block.splitlines() if line.strip()}
    assert_that(inputs).is_equal_to(filters)
