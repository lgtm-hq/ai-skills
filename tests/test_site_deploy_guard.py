"""Exercise the Pages deploy guard that stops older revisions replacing newer ones."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - runs the repository's own script with explicit argv
from pathlib import Path

import pytest
from assertpy import assert_that

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "ci" / "site" / "deploy-guard.sh"
NEW = "b" * 40
OLD = "a" * 40
BASH = shutil.which("bash") or "/bin/bash"


def run_guard(
    tmp_path: Path,
    *,
    event: str,
    head: str,
    main: str,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Run the guard with a fixed tip of main and return its result and output file.

    Args:
        tmp_path: Directory for the GITHUB_OUTPUT file.
        event: Value for EVENT_NAME.
        head: Value for HEAD_SHA.
        main: Value for MAIN_SHA, the simulated tip of main.

    Returns:
        The completed process and the contents written to GITHUB_OUTPUT.
    """
    output = tmp_path / "output"
    output.write_text("", encoding="utf-8")
    result = subprocess.run(  # nosec B603 - fixed script path and arguments
        [BASH, str(SCRIPT)],
        env={
            "PATH": "/usr/bin:/bin",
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


def test_deploys_the_tip_of_main(tmp_path: Path) -> None:
    """A quality run for the current tip of main deploys."""
    result, output = run_guard(tmp_path, event="workflow_run", head=NEW, main=NEW)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to("deploy=true\n")


def test_skips_a_superseded_revision(tmp_path: Path) -> None:
    """A late completion for an older commit does not roll Pages back."""
    result, output = run_guard(tmp_path, event="workflow_run", head=OLD, main=NEW)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to("deploy=false\n")
    assert_that(result.stdout).contains("superseded")


def test_manual_dispatch_always_deploys(tmp_path: Path) -> None:
    """A manual dispatch from main deploys without comparing revisions."""
    _, output = run_guard(tmp_path, event="workflow_dispatch", head=OLD, main=NEW)
    assert_that(output).is_equal_to("deploy=true\n")


@pytest.mark.parametrize(
    ("head", "main"),
    [("abc123", NEW), (NEW, "not-a-sha")],
)
def test_rejects_malformed_revisions(tmp_path: Path, head: str, main: str) -> None:
    """Short or unreadable SHAs fail closed instead of deploying.

    Args:
        tmp_path: Directory for the GITHUB_OUTPUT file.
        head: Value for HEAD_SHA.
        main: Value for MAIN_SHA.
    """
    result, output = run_guard(tmp_path, event="workflow_run", head=head, main=main)
    assert_that(result.returncode).is_equal_to(1)
    assert_that(output).is_empty()
