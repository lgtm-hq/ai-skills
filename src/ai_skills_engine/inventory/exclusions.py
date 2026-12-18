"""Apply a vendor's path exclusions to its package declarations (ADR 0012)."""

from collections.abc import Sequence
from dataclasses import replace

from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.manifest.capability import Capability
from ai_skills_engine.manifest.identity import Role
from ai_skills_engine.manifest.package import Package
from ai_skills_engine.manifest.resource_record import Resource
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.registry.exclusions import (
    SKILL_MARKER,
    check_exclusion,
    exclusion_for,
    reject_explicit,
    require_matched,
)

type Declarations = tuple[tuple[Package, dict[str, str]], ...]


def _marker(item: Capability | Resource) -> str | None:
    """Name the file that identifies a directory item.

    Args:
        item: Declared capability or resource.

    Returns:
        ``SKILL.md`` for skills, otherwise None.
    """
    return (
        SKILL_MARKER
        if isinstance(item, Capability) and item.role == Role.SKILL
        else None
    )


def _explicit_paths(
    *, vendor: Vendor, declarations: Declarations
) -> tuple[frozenset[str], frozenset[str]]:
    """Collect item paths the consumer mapping names, not discovers.

    Args:
        vendor: Mapped vendor declaration.
        declarations: Packages returned by the mapping, in mapping order.

    Returns:
        Listed skills, ``extraSkills``, ``extraFiles`` and agent files, and
        the subset that are files rather than skill directories.
    """
    mapping = vendor.mapping
    if mapping is None or mapping.packages is None:
        return frozenset(), frozenset()
    paths: set[str] = set()
    files: set[str] = set()
    for mapped, (package, _) in zip(mapping.packages, declarations, strict=True):
        paths.update(mapped.extra_skills or ())
        files.update(mapped.extra_files or ())
        files.update(f"agents/{name}.md" for name in mapped.agents or ())
        if mapped.skills != "*":
            paths.update(
                item.path for item in package.capabilities if item.role == Role.SKILL
            )
    return frozenset(paths | files), frozenset(files)


def apply_exclusions(
    *,
    vendor: Vendor,
    declarations: Sequence[tuple[Package, dict[str, str]]],
    imported: bool,
) -> tuple[Declarations, tuple[ExcludedItem, ...]]:
    """Drop every capability and resource that a path exclusion covers.

    Args:
        vendor: Consumer vendor declaration with its exclusions.
        declarations: Mapped or imported packages with their aliases.
        imported: The packages come from the vendor's own manifest, so every
            item is excludable. Otherwise only discovered skills are.

    Returns:
        Declarations without excluded items, and the excluded items, sorted.

    Raises:
        ValueError: On an invalid exclusion, one that matches nothing, or one
            that covers an item the consumer mapping declares explicitly.
    """
    found = tuple(declarations)
    exclusions = tuple(
        check_exclusion(path=item.path, reason=item.reason, label=f"vendor {vendor.id}")
        for item in vendor.exclude_paths
    )
    if not exclusions:
        return found, ()
    paths = [item.path for item in exclusions]
    if duplicates := sorted({path for path in paths if paths.count(path) > 1}):
        raise ValueError(
            f"vendor {vendor.id}: duplicate exclude path {duplicates[0]!r}"
        )
    if not imported:
        explicit, non_skills = _explicit_paths(vendor=vendor, declarations=found)
        for path in sorted(explicit):
            reject_explicit(
                vendor=vendor.id,
                exclusions=exclusions,
                path=path,
                marker=None if path in non_skills else SKILL_MARKER,
            )
    items: list[Capability | Resource] = []
    for package, _ in found:
        items.extend(package.capabilities)
        items.extend(package.resources)
    require_matched(
        vendor=vendor.id,
        exclusions=exclusions,
        items=((item.path, _marker(item)) for item in items),
    )
    excluded: set[ExcludedItem] = set()

    def covered(item: Capability | Resource) -> bool:
        """Record an item a path exclusion covers, with that exclusion's reason."""
        match = exclusion_for(
            path=item.path, exclusions=exclusions, marker=_marker(item)
        )
        if match is not None:
            excluded.add(
                ExcludedItem(
                    vendor=vendor.id,
                    path=item.path,
                    exclusion=match.path,
                    reason=match.reason,
                )
            )
        return match is not None

    filtered = tuple(
        (
            replace(
                package,
                capabilities=tuple(
                    item for item in package.capabilities if not covered(item)
                ),
                resources=tuple(
                    item for item in package.resources if not covered(item)
                ),
            ),
            aliases,
        )
        for package, aliases in found
    )
    for (package, _), (kept, _) in zip(found, filtered, strict=True):
        projection = package.artifact_resources
        kept_paths = {item.path for item in kept.capabilities}
        if projection is not None and (
            bound := sorted(
                item.path
                for item in package.capabilities
                if item.path not in kept_paths
                and f"{item.role}/{item.id}" in projection.bindings
            )
        ):
            raise ValueError(
                f"vendor {vendor.id}: an exclusion covers {bound[0]!r}, which "
                "artifactResources binds; remove that binding first"
            )
    return filtered, tuple(sorted(excluded))
