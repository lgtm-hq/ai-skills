"""Exercise how a Pages deployment chooses the revision it publishes."""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs git and the repository's own script with explicit argv
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "ci" / "site" / "resolve-deploy-revision.sh"
WORKFLOW = REPO / ".github" / "workflows" / "deploy-pages.yml"
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git") or "/usr/bin/git"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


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
        env={**os.environ, **GIT_ENV},
    )
    return result.stdout.strip()


def add_commit(repo: Path, path: str) -> str:
    """Change one file, record it as a new revision and return the revision SHA.

    Args:
        repo: Repository directory.
        path: File to change, relative to the repository.

    Returns:
        The new revision SHA.
    """
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write("change\n")
    git(repo, "add", "--", path)
    git(repo, "commit", "--quiet", "--no-gpg-sign", "-m", f"change {path}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create an empty scratch repository on main.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The repository directory.
    """
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "--quiet", "--initial-branch=main")
    return directory


def resolve(
    repo: Path,
    *,
    main: str,
    checked: list[str],
    checkout: bool = False,
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    """Run the resolver with a given tip of main and set of checked revisions.

    Args:
        repo: Repository containing the revisions.
        main: Value for MAIN_SHA, the tip of main.
        checked: Revisions whose quality run succeeded.
        checkout: Whether the resolver checks out its choice.

    Returns:
        The completed process and the key/value pairs written to GITHUB_OUTPUT.
    """
    output = repo.parent / "output"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(  # nosec B603 - fixed script path and arguments
        [BASH, str(SCRIPT)],
        cwd=repo,
        env={
            **GIT_ENV,
            "PATH": os.pathsep.join([str(Path(GIT).parent), "/usr/bin", "/bin"]),
            "MAIN_SHA": main,
            "CHECKED_SHAS": "\n".join(checked),
            "CHECKOUT": "true" if checkout else "false",
            "GITHUB_OUTPUT": str(output),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    pairs = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if line
    )
    return result, pairs


def test_deploys_the_checked_tip_of_main(repo: Path) -> None:
    """The newest commit deploys once its quality run succeeds.

    Args:
        repo: Scratch repository.
    """
    tip = add_commit(repo, "docs/guide.md")
    result, output = resolve(repo, main=tip, checked=[tip])
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to({"deploy": "true", "sha": tip})


def test_displaced_queue_still_publishes_the_newest_checked_commit(repo: Path) -> None:
    """Overlap: older A finishes late and replaces newer B's pending run.

    Both A's and B's quality runs succeeded. Whichever deployment run survives
    the single-pending concurrency queue publishes B, never A.

    Args:
        repo: Scratch repository.
    """
    older = add_commit(repo, "docs/a.md")
    newer = add_commit(repo, "docs/b.md")
    _, output = resolve(repo, main=newer, checked=[older, newer])
    assert_that(output).is_equal_to({"deploy": "true", "sha": newer})
    _, reordered = resolve(repo, main=newer, checked=[newer, older])
    assert_that(reordered).is_equal_to({"deploy": "true", "sha": newer})


def test_unrelated_later_push_keeps_the_checked_site(repo: Path) -> None:
    """A later push that started no quality run does not block the checked docs.

    Args:
        repo: Scratch repository.
    """
    docs = add_commit(repo, "docs/guide.md")
    unrelated = add_commit(repo, "src/engine.py")
    result, output = resolve(repo, main=unrelated, checked=[docs])
    assert_that(output).is_equal_to({"deploy": "true", "sha": docs})
    assert_that(result.stdout).contains("newest checked commit")


def test_pending_or_failed_newer_check_keeps_the_last_good_site(repo: Path) -> None:
    """A newer site change without a successful check is not published yet.

    Args:
        repo: Scratch repository.
    """
    good = add_commit(repo, "docs/a.md")
    pending = add_commit(repo, "docs/b.md")
    _, output = resolve(repo, main=pending, checked=[good])
    assert_that(output).is_equal_to({"deploy": "true", "sha": good})


def test_ignores_checked_revisions_that_are_not_on_main(repo: Path) -> None:
    """A checked revision outside main's first-parent history is never chosen.

    Args:
        repo: Scratch repository.
    """
    base = add_commit(repo, "docs/a.md")
    git(repo, "checkout", "--quiet", "-b", "side")
    side = add_commit(repo, "docs/side.md")
    git(repo, "checkout", "--quiet", "main")
    tip = add_commit(repo, "src/engine.py")
    _, output = resolve(repo, main=tip, checked=[side])
    assert_that(output).is_equal_to({"deploy": "false"})
    _, with_base = resolve(repo, main=tip, checked=[side, base])
    assert_that(with_base).is_equal_to({"deploy": "true", "sha": base})


def test_checks_out_the_chosen_revision(repo: Path) -> None:
    """The build runs on the chosen revision, so its stamp names that commit.

    Args:
        repo: Scratch repository.
    """
    chosen = add_commit(repo, "docs/a.md")
    tip = add_commit(repo, "src/engine.py")
    result, _ = resolve(repo, main=tip, checked=[chosen], checkout=True)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(git(repo, "rev-parse", "HEAD")).is_equal_to(chosen)


def test_rejects_an_unreadable_tip(repo: Path) -> None:
    """An unreadable tip of main fails closed.

    Args:
        repo: Scratch repository.
    """
    add_commit(repo, "docs/a.md")
    result, output = resolve(repo, main="not-a-sha", checked=[])
    assert_that(result.returncode).is_equal_to(1)
    assert_that(output).is_empty()


def test_workflow_resolves_inside_the_serialized_pages_group() -> None:
    """The resolver runs in the build job, under the workflow's pages group."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert_that(workflow["concurrency"]).is_equal_to(
        {"group": "pages", "cancel-in-progress": False},
    )
    build = workflow["jobs"]["build"]
    assert_that(build["permissions"]).contains_entry({"actions": "read"})
    steps = {step.get("id"): step for step in build["steps"]}
    assert_that(steps["revision"]["run"]).contains("resolve-deploy-revision.sh")
    assert_that(build["outputs"]["deploy"]).contains("steps.revision.outputs.deploy")
    assert_that(workflow["jobs"]["deploy"]["if"]).contains("needs.build.outputs.deploy")
