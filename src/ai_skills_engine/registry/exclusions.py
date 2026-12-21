"""Match vendor items against path exclusions (ADR 0012 section 4).

An exclusion names an exact file, a directory or a glob relative to the vendor
repository root. It removes every whole item (a skill directory, an agent or
other capability file, a resource) whose path, or any ancestor of that path,
matches. A skill is also removed when the exclusion is the exact path of its
``SKILL.md``. A glob never matches through ``SKILL.md``: it must name the skill
directories themselves, so ``**/*.md`` cannot remove every skill by accident.

Globs follow :meth:`pathlib.PurePath.full_match`, the matcher behind the
``Path.glob`` expansion of ``skillsRoot``. ``*`` and ``?`` stay inside one path
segment, a whole ``**`` segment spans any number of segments, and ``[...]`` is
a character class (``[!...]`` negates it). Dot-directories get no special
treatment: ``*`` matches ``.hidden``. Braces and a bare ``!`` are literal
characters: ``{a,b}`` is not expanded and ``!`` does not negate. Matching is
case-sensitive. Exclusions are a plain union evaluated once per vendor tree,
with no negation or ordering.

A preference exclusion never removes part of a delivered item. ai-skills wraps
vendor items whole. Their files often depend on shared scripts or other
skills, so dropping one file out of preference is unsafe. Edit the mapping
to change explicit selections. Security rules use the inventory graph instead.
"""

import glob
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import PurePosixPath

from ai_skills_engine.registry.path_exclusion import PathExclusion

MAX_REASON_LENGTH = 200
SKILL_MARKER = "SKILL.md"
_GLOB_CHARACTERS = frozenset("*?[")
# C0 and C1 controls, DEL and the Unicode line and paragraph separators: none
# of them may reach a path or a report line.
_CONTROL = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029]")

type Item = tuple[str, str | None]
"""An item path and its optional marker file name (``SKILL.md`` for skills)."""


@dataclass(frozen=True, slots=True)
class _Compiled:
    """Exclusion patterns compiled once per vendor.

    Attributes:
        literal: Each literal path mapped to its first manifest position.
        globs: Manifest position and compiled matcher of each glob.
    """

    literal: Mapping[str, int]
    globs: tuple[tuple[int, re.Pattern[str]], ...]


def is_glob(path: str) -> bool:
    """Tell whether an exclusion path uses glob syntax.

    Args:
        path: Exclusion path.

    Returns:
        True when ``*``, ``?`` or ``[`` appears.
    """
    return not _GLOB_CHARACTERS.isdisjoint(path)


@lru_cache(maxsize=256)
def _regex(pattern: str) -> re.Pattern[str]:
    """Compile one glob with :meth:`pathlib.PurePath.full_match` semantics.

    Args:
        pattern: Glob relative to the vendor root.

    Returns:
        Case-sensitive matcher for a whole relative POSIX path.
    """
    return re.compile(
        glob.translate(pattern, recursive=True, include_hidden=True, seps="/")
    )


@lru_cache(maxsize=64)
def _compile(paths: tuple[str, ...]) -> _Compiled:
    """Index literal paths and precompile globs.

    Args:
        paths: Exclusion paths in manifest order.

    Returns:
        Lookup structures shared by every match against these exclusions.
    """
    literal: dict[str, int] = {}
    globs: list[tuple[int, re.Pattern[str]]] = []
    for index, path in enumerate(paths):
        if is_glob(path):
            globs.append((index, _regex(path)))
        else:
            literal.setdefault(path, index)
    return _Compiled(literal=literal, globs=tuple(globs))


def _candidates(path: str) -> tuple[str, ...]:
    """List an item path and each of its ancestors.

    Args:
        path: Item path relative to the vendor root.

    Returns:
        The path first, then each ancestor up to the first segment.
    """
    parts = path.split("/")
    return tuple("/".join(parts[:end]) for end in range(len(parts), 0, -1))


def _first(*, compiled: _Compiled, path: str, marker: str | None, limit: int) -> int:
    """Find the earliest exclusion covering an item.

    Args:
        compiled: Compiled exclusions.
        path: Item path relative to the vendor root.
        marker: File that identifies a directory item, such as ``SKILL.md``.
        limit: Number of exclusions, returned when none covers the item.

    Returns:
        Manifest position of the covering exclusion, or ``limit``.
    """
    candidates = _candidates(path)
    best = min(compiled.literal.get(candidate, limit) for candidate in candidates)
    if marker:
        best = min(best, compiled.literal.get(f"{path}/{marker}", limit))
    for index, regex in compiled.globs:
        if index >= best:
            break
        if any(regex.match(candidate) for candidate in candidates):
            return index
    return best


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
            Only an exact (non-glob) exclusion matches through it.

    Returns:
        The covering exclusion, or None when the item is delivered.
    """
    declared = tuple(exclusions)
    if not declared:
        return None
    index = _first(
        compiled=_compile(tuple(item.path for item in declared)),
        path=path,
        marker=marker,
        limit=len(declared),
    )
    return declared[index] if index < len(declared) else None


def _marker_glob(
    *, vendor: str, exclusions: tuple[PathExclusion, ...], items: tuple[Item, ...]
) -> None:
    """Refuse a glob that reaches a skill only through its ``SKILL.md``.

    Args:
        vendor: Vendor alias for the diagnostic.
        exclusions: Declared exclusions in manifest order.
        items: Every item of the vendor slice, with its marker.

    Raises:
        ValueError: Naming the vendor, the glob and the marker file it matches.
    """
    for exclusion in exclusions:
        if not is_glob(exclusion.path):
            continue
        regex = _regex(exclusion.path)
        for path, marker in items:
            if (
                marker
                and regex.match(f"{path}/{marker}")
                and not any(regex.match(item) for item in _candidates(path))
            ):
                raise ValueError(
                    f"vendor {vendor}: exclusion {exclusion.path!r} matches "
                    f"{path + '/' + marker!r}; a glob must name whole skill "
                    f"directories (such as {path!r}), never their {marker}"
                )


def _container(*, pattern: str, items: Iterable[Item]) -> Item | None:
    """Find a delivered item that an unmatched exclusion points inside.

    Args:
        pattern: Exclusion path or glob that matched no whole item.
        items: Delivered items with their markers.

    Returns:
        The first item, by path, matching a proper prefix of the pattern.
        Only prefixes before any ``**`` segment count: ``**`` can stand for
        any item, so ``**/typo`` is reported as matching nothing, not as
        being inside whichever item sorts first.
    """
    parts = pattern.split("/")
    fixed = parts[: parts.index("**")] if "**" in parts else parts
    matchers: tuple[Callable[[str], object], ...] = tuple(
        _regex(prefix).match if is_glob(prefix) else prefix.__eq__
        for prefix in (
            "/".join(parts[:end]) for end in range(1, min(len(fixed) + 1, len(parts)))
        )
    )
    return next(
        (
            item
            for item in sorted(items, key=lambda item: item[0])
            if any(matcher(item[0]) for matcher in matchers)
        ),
        None,
    )


def require_matched(
    *,
    vendor: str,
    exclusions: Iterable[PathExclusion],
    items: Iterable[Item],
    delivered: Iterable[Item] = (),
) -> None:
    """Fail on a glob through ``SKILL.md`` or an exclusion that removes nothing.

    Args:
        vendor: Vendor alias for the diagnostic.
        exclusions: Declared exclusions in manifest order.
        items: Every excludable item found for the vendor, with its marker.
        delivered: Further items the slice always delivers, such as skills
            the mapping lists by name.

    Raises:
        ValueError: Naming the vendor and the first unusable exclusion path,
            and the delivered item it points inside, if any.
    """
    declared = tuple(exclusions)
    if not declared:
        return
    found = tuple(items)
    kept = tuple(delivered)
    _marker_glob(vendor=vendor, exclusions=declared, items=(*found, *kept))
    compiled = _compile(tuple(item.path for item in declared))
    unmatched = dict.fromkeys(range(len(declared)))
    for path, marker in found:
        candidates = _candidates(path)
        for candidate in candidates:
            unmatched.pop(compiled.literal.get(candidate, -1), None)
        if marker:
            unmatched.pop(compiled.literal.get(f"{path}/{marker}", -1), None)
        for index, regex in compiled.globs:
            if index in unmatched and any(
                regex.match(candidate) for candidate in candidates
            ):
                del unmatched[index]
        if not unmatched:
            return
    exclusion = declared[min(unmatched)]
    inside = _container(
        pattern=exclusion.path,
        items=(
            *(
                item
                for item in found
                if exclusion_for(path=item[0], exclusions=declared, marker=item[1])
                is None
            ),
            *kept,
        ),
    )
    if inside is not None:
        noun = "skill" if inside[1] == SKILL_MARKER else "item"
        raise ValueError(
            f"vendor {vendor}: exclusion {exclusion.path!r} is inside the "
            f"delivered {noun} {inside[0]!r}, and an exclusion never removes part "
            f"of an item: exclude the whole {noun} or drop the exclusion"
        )
    raise ValueError(
        f"vendor {vendor}: exclusion {exclusion.path!r} matches nothing; "
        "it must name a whole skill, file or directory that the vendor "
        "slice would otherwise deliver"
    )


def reject_nested(
    *, vendor: str, path: str, exclusion: str, kept: Mapping[str, str]
) -> None:
    """Reject an excluded item that still ships inside a delivered directory.

    Args:
        vendor: Vendor alias for the diagnostic.
        path: Excluded item path relative to the vendor root.
        exclusion: Pattern that removed the item.
        kept: Delivered paths mapped to their diagnostic nouns.

    Raises:
        ValueError: If a delivered directory contains the excluded item.
    """
    for parent in PurePosixPath(path).parents:
        if noun := kept.get(str(parent)):
            raise ValueError(
                f"vendor {vendor}: exclusion {exclusion!r} covers "
                f"{path!r} inside the delivered {noun} {str(parent)!r}; "
                f"exclude the whole {noun} or drop the exclusion"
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


def check_exclusion(
    *,
    path: object,
    reason: object,
    label: str,
    category: object = None,
    cause: object = None,
) -> PathExclusion:
    """Validate one exclusion's path and reason.

    Args:
        path: Raw path or glob.
        cause: Required accidental attestation for security exclusions.
        category: Optional security designation.
        reason: Raw reason, or None when the entry has none.
        label: Context for the diagnostic.

    Returns:
        The validated exclusion.

    Raises:
        ValueError: On an unsafe or empty path, or a missing, blank, overlong
            or multi-line reason.
    """
    if (
        not isinstance(path, str)
        or not path
        or path.startswith("/")
        or path.endswith("/")
        or "\\" in path
        or _CONTROL.search(path)
        or any(part in {"", ".", ".."} for part in path.split("/"))
    ):
        raise ValueError(f"{label}: exclude path must be a relative, canonical path")
    if reason is None:
        raise ValueError(
            f"{label}: exclude {path!r} has no reason; every exclusion needs one "
            f"of 1 to {MAX_REASON_LENGTH} characters saying why it is not delivered"
        )
    if (
        not isinstance(reason, str)
        or not reason.strip()
        or len(reason) > MAX_REASON_LENGTH
    ):
        raise ValueError(
            f"{label}: exclude {path!r} needs a reason of 1 to "
            f"{MAX_REASON_LENGTH} characters"
        )
    if _CONTROL.search(reason):
        raise ValueError(
            f"{label}: exclude {path!r} reason must be one line without "
            "control characters"
        )
    if category is not None and category != "security":
        raise ValueError(f"{label}: exclude category must be security when present")
    if category == "security" and is_glob(path):
        raise ValueError(f"{label}: security exclusions require an exact path")
    if category == "security" and cause != "accidental":
        raise ValueError(
            f"{label}: security exclusions require cause: accidental. "
            "Move malicious or compromised sources to retiredVendors immediately."
        )
    if cause is not None and (not isinstance(cause, str) or category is None):
        raise ValueError(f"{label}: cause requires category: security")
    return PathExclusion(path=path, reason=reason, category=category, cause=cause)


def parse_exclusions(value: object, *, label: str) -> tuple[PathExclusion, ...]:
    """Strictly parse a ``vendors.yaml`` exclusion list.

    Args:
        value: Path and reason mappings with optional security metadata.
        label: Context for diagnostics.

    Returns:
        Exclusions in declaration order.

    Raises:
        TypeError: If the value is not a list.
        ValueError: On unknown keys, a missing reason, duplicate paths or
            invalid entries.
    """
    if not isinstance(value, list):
        raise TypeError(f"{label}: exclude must be a list")
    result: list[PathExclusion] = []
    for item in value:
        if not isinstance(item, dict) or not set(item) <= {
            "path",
            "reason",
            "category",
            "cause",
        }:
            raise ValueError(
                f"{label}: exclude entries require path and reason and may also "
                "specify category and cause"
            )
        if "category" in item and item["category"] is None:
            raise ValueError(f"{label}: exclude category must be security when present")
        if "cause" in item and "category" not in item:
            raise ValueError(f"{label}: cause requires category: security")
        exclusion = check_exclusion(
            path=item.get("path"),
            reason=item.get("reason"),
            label=label,
            category=item.get("category"),
            cause=item.get("cause"),
        )
        if any(previous.path == exclusion.path for previous in result):
            raise ValueError(f"{label}: duplicate exclude path {exclusion.path!r}")
        result.append(exclusion)
    return tuple(result)
