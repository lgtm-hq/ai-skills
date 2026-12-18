"""Match vendor items against path exclusions (ADR 0012 section 4).

An exclusion names an exact file, a directory or a glob relative to the vendor
repository root. It removes every whole item (a skill directory, an agent or
other capability file, a resource) whose path, or any ancestor of that path,
matches. A skill is also removed when the exclusion names its ``SKILL.md``.
Globs use :meth:`pathlib.PurePath.full_match`, the matcher behind the
``Path.glob`` expansion of ``skillsRoot``: ``*`` stays inside one segment and a
whole ``**`` segment spans any number of them. Matching is case-sensitive.
Exclusions are a plain union evaluated once per vendor tree, with no negation
or ordering. They never remove part of an item, and never an item the
consumer's own mapping names explicitly: edit the mapping instead.
"""

from collections.abc import Iterable
from pathlib import PurePosixPath

from ai_skills_engine.registry.path_exclusion import PathExclusion

MAX_REASON_LENGTH = 200
SKILL_MARKER = "SKILL.md"

type Item = tuple[str, str | None]
"""An item path and its optional marker file name (``SKILL.md`` for skills)."""


def exclusion_for(
    *,
    path: str,
    exclusions: Iterable[PathExclusion],
    marker: str | None = None,
) -> PathExclusion | None:
    """Return the first exclusion covering an item.

    Args:
        path: Item path relative to the vendor repository root.
        exclusions: Declared exclusions in manifest order.
        marker: File that identifies a directory item, such as ``SKILL.md``.

    Returns:
        The covering exclusion, or None when the item is delivered.
    """
    item = PurePosixPath(path)
    candidates = (
        item,
        *item.parents[:-1],
        *((item / marker,) if marker else ()),
    )
    return next(
        (
            exclusion
            for exclusion in exclusions
            if any(
                candidate.full_match(exclusion.path, case_sensitive=True)
                for candidate in candidates
            )
        ),
        None,
    )


def require_matched(
    *, vendor: str, exclusions: Iterable[PathExclusion], items: Iterable[Item]
) -> None:
    """Fail on the first exclusion that removes no item.

    Args:
        vendor: Vendor alias for the diagnostic.
        exclusions: Declared exclusions in manifest order.
        items: Every candidate item found for the vendor, with its marker.

    Raises:
        ValueError: Naming the vendor and the first unmatched exclusion path.
    """
    found = tuple(items)
    for exclusion in exclusions:
        if not any(
            exclusion_for(path=path, exclusions=(exclusion,), marker=marker)
            for path, marker in found
        ):
            raise ValueError(
                f"vendor {vendor}: exclusion {exclusion.path!r} matches nothing; "
                "it must name a whole skill, file or directory that the vendor "
                "slice would otherwise deliver"
            )


def reject_explicit(
    *,
    vendor: str,
    exclusions: Iterable[PathExclusion],
    path: str,
    marker: str | None = SKILL_MARKER,
) -> None:
    """Fail when an exclusion covers an item the consumer mapping names.

    Args:
        vendor: Vendor alias for the diagnostic.
        exclusions: Declared exclusions in manifest order.
        path: Explicitly declared item path relative to the vendor root.
        marker: ``SKILL.md`` for a skill directory, None for a file.

    Raises:
        ValueError: Naming the vendor, the exclusion and the declared item.
    """
    match = exclusion_for(path=path, exclusions=exclusions, marker=marker)
    if match is not None:
        raise ValueError(
            f"vendor {vendor}: exclusion {match.path!r} covers {path!r}, which the "
            "mapping declares explicitly; remove it from the mapping instead"
        )


def check_exclusion(*, path: object, reason: object, label: str) -> PathExclusion:
    """Validate one exclusion's path and reason.

    Args:
        path: Raw path or glob.
        reason: Raw reason.
        label: Context for the diagnostic.

    Returns:
        The validated exclusion.

    Raises:
        ValueError: On an unsafe or empty path, or a blank or overlong reason.
    """
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or path.endswith("/")
        or "\\" in path
        or any(ord(char) < 32 or char == "\x7f" for char in path)
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise ValueError(f"{label}: exclude path must be a relative, canonical path")
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > MAX_REASON_LENGTH
    ):
        raise ValueError(
            f"{label}: exclude {path!r} needs a reason of 1 to "
            f"{MAX_REASON_LENGTH} characters"
        )
    return PathExclusion(path=path, reason=reason)


def parse_exclusions(value: object, *, label: str) -> tuple[PathExclusion, ...]:
    """Strictly parse a ``vendors.yaml`` exclusion list.

    Args:
        value: Raw list of ``{path, reason}`` mappings.
        label: Context for diagnostics.

    Returns:
        Exclusions in declaration order.

    Raises:
        TypeError: If the value is not a list.
        ValueError: On unknown keys, duplicate paths or invalid entries.
    """
    if not isinstance(value, list):
        raise TypeError(f"{label}: exclude must be a list")
    result: list[PathExclusion] = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"path", "reason"}:
            raise ValueError(f"{label}: exclude entries need exactly path and reason")
        exclusion = check_exclusion(
            path=item["path"], reason=item["reason"], label=label
        )
        if any(previous.path == exclusion.path for previous in result):
            raise ValueError(f"{label}: duplicate exclude path {exclusion.path!r}")
        result.append(exclusion)
    return tuple(result)
