"""Map source links to delivered artifact and plugin coordinates."""

import os
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from urllib.parse import quote, urlsplit

from ai_skills_engine.artifacts.upstream_links import Upstream, host_variable
from ai_skills_engine.registry.safe_tree import _local_markdown_path


def payload_destination(target: Path, coordinates: Mapping[Path, str]) -> str | None:
    """Find a declared file or an unambiguous directory's output coordinate.

    Args:
        target: Source-coordinate path.
        coordinates: Declared physical source files and output files.

    Returns:
        File/directory coordinate, or None when not declared or ambiguous.
    """
    if target in coordinates:
        return coordinates[target]
    if not target.is_dir():
        return None
    candidates = set()
    for source, destination in coordinates.items():
        if not source.is_relative_to(target):
            continue
        suffix = source.relative_to(target)
        output = PurePosixPath(destination)
        depth = len(suffix.parts) - 1
        if depth >= len(output.parents):
            return None
        candidate = output.parents[depth]
        if candidate / suffix != output:
            return None
        candidates.add(str(candidate))
    return next(iter(candidates)) if len(candidates) == 1 else None


def relocate_link(
    raw: str,
    *,
    original: Path,
    relative: str,
    coordinates: Mapping[Path, str],
    upstream: Upstream | None = None,
) -> str | None:
    """Relocate one operand using declared, observed source coordinates.

    Args:
        raw: Source-coordinate path or URL.
        original: Containing source file.
        relative: Capability-local containing output file.
        coordinates: Declared physical source to output file mapping.
        upstream: Vendor tree for repository-relative paths, if applicable.

    Returns:
        Relocated destination or None for remote or unknown links. Unchanged
        payload links return their original spelling for vendors and None otherwise.
    """
    local = _local_markdown_path(raw_target=raw)
    if local is None or (upstream is not None and host_variable(raw)):
        return None
    target = (
        upstream.root_target(local)
        if upstream is not None and local.startswith("/")
        else original.parent / local
    )
    if target is None:
        return None
    mapped = payload_destination(target.resolve(), coordinates)
    if mapped is None:
        return None
    moved = os.path.relpath(mapped, start=str(PurePosixPath(relative).parent))
    parts = urlsplit(raw)
    if parts.path.endswith("/") and not moved.endswith("/"):
        moved += "/"  # Keep a directory reference spelled as one.
    rewritten = quote(moved, safe="/.-_~")
    if parts.query:
        rewritten += "?" + parts.query
    if parts.fragment:
        rewritten += "#" + parts.fragment
    return rewritten if upstream is not None or rewritten != raw else None
