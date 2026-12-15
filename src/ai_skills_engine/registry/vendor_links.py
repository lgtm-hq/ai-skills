"""Resolve vendor file aliases inside private checkouts without following escapes."""

import sys
from pathlib import Path

from ai_skills_engine.registry.ingest_checks import safe_diagnostic, validate_input_tree
from ai_skills_engine.registry.vendor import Vendor


def warn_skipped_link(
    *,
    vendor: str,
    name: str,
    reason: str = "outside the checkout, cyclic, dangling or not a file",
) -> None:
    """Report a skipped link without exposing its target.

    Args:
        vendor: Consumer alias.
        name: Vendor-relative link name.
        reason: Reason the link cannot be used.
    """
    print(
        safe_diagnostic(f"warning: vendor {vendor}: skipping symlink {name}: {reason}"),
        file=sys.stderr,
    )


def alias_target(*, root: Path, path: Path) -> Path | None:
    """Resolve one link without traversing links or leaving the pinned tree.

    Check each parent before processing the next component, even when a later
    ``..`` would erase it. The caller decides whether to follow a leaf link.

    Args:
        root: Pinned input boundary.
        path: Symlink below verified directories in the pin.

    Returns:
        The contained target path, or None for an escape or missing parent.

    Raises:
        ValueError: If a later traversal would hide an invalid parent.
    """
    target = path.readlink()
    if target.is_absolute() or "\\" in str(target):
        return None
    current = path.parent
    for index, part in enumerate(target.parts):
        if part == "..":
            if current == root:
                return None
            current = current.parent
        else:
            current /= part
            if index < len(target.parts) - 1 and (
                current.is_symlink() or not current.is_dir()
            ):
                if ".." in target.parts[index + 1 :]:
                    raise ValueError(
                        f"symlink rejected: {path}: invalid alias component"
                    )
                return None
    return current


def file_link_targets(*, root: Path) -> dict[Path, Path | None]:
    """Resolve the original file link graph without changing any entries.

    Args:
        root: Structurally checked vendor tree.

    Returns:
        Each link and its regular file target, or None for a skipped link.
    """
    links = {
        path: alias_target(root=root, path=path)
        for directory, _, filenames in root.walk()
        for name in filenames
        if (path := directory / name).is_symlink()
    }
    # Collapse each chain once, including all links leading into a cycle.
    for path in links:
        seen: set[Path] = set()
        target: Path | None = path
        while target is not None and target in links:
            if target in seen:
                target = None
                break
            seen.add(target)
            target = links[target]
        if target is not None and (target.is_symlink() or not target.is_file()):
            target = None
        for alias in seen:
            links[alias] = target
    return links


def materialize_file_links(*, root: Path, vendor: Vendor) -> None:
    """Resolve file aliases only in the private, digest-verified checkout.

    Resolve against the original graph before changing any entry. Hard links
    preserve modes without copying a large file once per alias. Count expanded
    bytes before re-pin drift analysis or inventory can read the tree.

    Args:
        root: Fresh extraction, never the caller's checkout or cached archive.
        vendor: Pin whose ingestion limits apply.
    """
    links = file_link_targets(root=root)
    if not links:
        return
    for path, target in links.items():
        path.unlink()
        if target is not None:
            path.hardlink_to(target)
        else:
            warn_skipped_link(
                vendor=vendor.id,
                name=path.relative_to(root).as_posix(),
            )
    validate_input_tree(root=root, vendor=vendor.id, limits=vendor.ingest_limits)
