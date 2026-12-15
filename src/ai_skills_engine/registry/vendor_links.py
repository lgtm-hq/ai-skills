"""Resolve vendor file aliases inside private checkouts without following escapes."""

import sys
from collections.abc import Mapping
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Any

from ai_skills_engine.manifest.load import load_consumer
from ai_skills_engine.registry.ingest_checks import safe_diagnostic, validate_input_tree
from ai_skills_engine.registry.vendor import Vendor


def symlink_is_content_bearing(
    *,
    relative: str,
    protected_roots: tuple[str, ...],
) -> bool:
    """Return whether a symlink sits inside or on the way to a root.

    A link is protected when it is at or below a root, or when it is a
    strict ancestor of a root pattern (a directory link named by the
    fixed prefix of a globbed ``skillsRoot``). Unlinking an ancestor
    would silently shrink which directories a glob matches, so ancestor
    links fail closed in ``validate_tree`` instead of being dropped.

    Args:
        relative: Symlink path relative to the vendor tree root.
        protected_roots: Ingested-tree paths or globs from the registry.

    Returns:
        Whether the link must be kept (and validated) rather than dropped.
    """
    parts = PurePosixPath(relative).parts
    for pattern in protected_roots:
        # Compare the common prefix in both directions. The shorter path
        # can be the link (ancestor) or the declared root (descendant).
        if all(
            part == component or fnmatchcase(name=part, pat=component)
            for part, component in zip(
                parts, PurePosixPath(pattern).parts, strict=False
            )
        ):
            return True
    return False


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
    links: dict[Path, Path | None] = {}
    for directory, _, filenames in root.walk():
        for name in filenames:
            path = directory / name
            if not path.is_symlink():
                continue
            try:
                links[path] = alias_target(root=root, path=path)
            except ValueError:
                # The strict provenance walk still rejects erased components.
                links[path] = None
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


def _payload_roots(
    *,
    root: Path,
    mapping: Mapping[str, Any],
) -> tuple[str, ...]:
    """Collect declared trees before pruning can change discovery or glob matches.

    Args:
        root: Private vendor checkout.
        mapping: Consumer-owned legacy package declarations.

    Returns:
        Paths and glob patterns protected by ADR 0006.

    Raises:
        ValueError: If the publisher manifest is symlinked or malformed.
    """
    manifest = root / "ai-skills.yaml"
    if manifest.is_symlink():
        raise ValueError("symlink rejected: ai-skills.yaml")
    protected = list(mapping.get("skillRoots", ()))
    for package in mapping.get("packages", ()):
        protected.append(package["skillsRoot"])
        protected.extend(package.get("extraSkills", ()))
        protected.extend(f"agents/{name}.md" for name in package.get("agents", ()))
        protected.extend(
            item["path"]
            for item in package.get("artifactResources", {}).get("resources", ())
        )
    if manifest.is_file():
        publication, _, _ = load_consumer(manifest, ignore_authority=True)
        for declared in publication.packages:
            protected.extend(item.path for item in declared.capabilities)
            protected.extend(item.path for item in declared.resources)
            if declared.artifact_resources:
                protected.extend(
                    item.path for item in declared.artifact_resources.resources
                )
    return tuple(protected)


def materialize_file_links(
    *,
    root: Path,
    vendor: Vendor,
    mapping: Mapping[str, Any] | None = None,
) -> None:
    """Resolve file aliases only in the private, digest-verified checkout.

    Resolve against the original graph before changing any entry. Hard links
    preserve modes without copying a large file once per alias. Count expanded
    bytes before re-pin drift analysis or inventory can read the tree.

    Args:
        root: Fresh extraction, never the caller's checkout or cached archive.
        vendor: Pin whose ingestion limits apply.
        mapping: Consumer-owned declarations for a manifestless pin.

    Raises:
        ValueError: If any link is inside or above a declared payload tree.
    """
    links = file_link_targets(root=root)
    if not links:
        return
    mapping = mapping or {}
    protected = (*vendor.skill_roots, *_payload_roots(root=root, mapping=mapping))
    extra_files = tuple(
        name
        for package in mapping.get("packages", ())
        for name in package.get("extraFiles", ())
    )
    for path, target in links.items():
        relative = path.relative_to(root).as_posix()
        # A standalone extraFile may itself be a valid documentation alias.
        # Its ancestors and contents of extra directories remain protected.
        if symlink_is_content_bearing(
            relative=relative,
            protected_roots=protected,
        ) or symlink_is_content_bearing(
            relative=relative,
            protected_roots=tuple(
                name for name in extra_files if name != relative or target is None
            ),
        ):
            raise ValueError(
                safe_diagnostic(
                    f"vendor {vendor.id}: symlink rejected in payload: {relative}"
                )
            )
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
