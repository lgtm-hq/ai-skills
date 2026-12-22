"""Repository discovery and portable payload path checks."""

from __future__ import annotations

import argparse
import ntpath
import unicodedata
from pathlib import Path

RENAME_PREFIX = ".ai-skills-rename-"


def find_repo_root(start: Path | None = None) -> Path:
    """Walk upward to a directory containing pyproject.toml and skills/.

    Args:
        start: Search directory, defaulting to the current working directory.

    Returns:
        Absolute repository root.

    Raises:
        ValueError: If no ancestor contains both repository markers.
    """
    directory = (start if start is not None else Path.cwd()).resolve()
    for candidate in (directory, *directory.parents):
        if (candidate / "pyproject.toml").is_file() and (candidate / "skills").is_dir():
            return candidate
    msg = f"No ai-skills repository above {directory}; use --repo-root PATH"
    raise ValueError(msg)


def resolve_repo_root(
    *, override: Path | None, parser: argparse.ArgumentParser
) -> Path:
    """Use an explicit root or report a discovery failure as a CLI error.

    Explicit roots retain the legacy ability to operate on small fixture trees.

    Args:
        override: Repository selected by the caller, if any.
        parser: Command parser for actionable diagnostics without a traceback.

    Returns:
        Selected repository path.
    """
    if override is not None:
        return override
    try:
        return find_repo_root()
    except ValueError as error:
        parser.error(str(error))


def safe_segment(part: str) -> bool:
    """Check one portable path component without consulting the filesystem.

    Args:
        part: Candidate file or directory name.

    Returns:
        Whether the name is safe on both POSIX and Windows.
    """
    return (
        part not in ("", ".", "..")
        and "/" not in part
        and "\\" not in part
        and ":" not in part
        and not part.endswith((" ", "."))
        and part.casefold() != ".git"
        and not ntpath.isreserved(part)
    )


def skill_destination_key(name: str) -> str:
    """Compare skill destinations across case and Unicode normalization forms.

    Args:
        name: Published skill directory name.

    Returns:
        Portable comparison key, never used as the installed spelling.
    """
    return unicodedata.normalize("NFC", name).casefold()


def valid_skill_names(names: object) -> bool:
    """Check the directory contract shared by the builder and installer.

    Args:
        names: Effective selection names or their JSON representation.

    Returns:
        Whether the skill has exactly one printable, safe directory name.
    """
    return (
        isinstance(names, (list, tuple))
        and len(names) == 1
        and isinstance(names[0], str)
        and names[0].isprintable()
        and safe_segment(names[0])
        and not skill_destination_key(names[0]).startswith(RENAME_PREFIX)
    )
