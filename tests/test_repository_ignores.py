"""Repository ignore rules never hide engine source modules."""

from __future__ import annotations

import shutil
import subprocess  # nosec B404 - fixed git argv, read-only ignore check
from pathlib import Path

import pytest
from assertpy import assert_that

ROOT = Path(__file__).resolve().parents[1]


def _ignored(path: str) -> bool:
    """Report whether case-insensitive git would ignore ``path``.

    Args:
        path: Repository-relative path, which need not exist.

    Returns:
        Whether ``git check-ignore`` matches an ignore rule.
    """
    git = shutil.which("git")
    assert_that(git).is_not_none()
    result = subprocess.run(  # nosec B603 - fixed git argv from shutil.which
        [
            str(git),
            "-c",
            "core.ignorecase=true",
            "check-ignore",
            "--no-index",
            "--quiet",
            path,
        ],
        cwd=ROOT,
        check=False,
    )
    return result.returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        "src/ai_skills_engine/manifest/new_module.py",
        "src/ai_skills_engine/manifest/projection.py",
    ],
)
def test_manifest_package_modules_are_not_ignored(path: str) -> None:
    """New modules under ``manifest/`` show up for git on case-insensitive volumes.

    Args:
        path: Module path that must stay visible.
    """
    assert_that(_ignored(path)).is_false()


def test_root_packaging_manifest_stays_ignored() -> None:
    """The setuptools ``MANIFEST`` at the repository root is still ignored."""
    assert_that(_ignored("MANIFEST")).is_true()
