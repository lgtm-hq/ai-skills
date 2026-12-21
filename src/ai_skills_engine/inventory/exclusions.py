"""Apply a vendor's path exclusions to its package declarations (ADR 0012)."""

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.inventory.security import (
    Declarations,
    secure_package,
    security_closures,
)
from ai_skills_engine.manifest.capability import Capability
from ai_skills_engine.manifest.identity import Role, matches
from ai_skills_engine.manifest.model import Manifest
from ai_skills_engine.manifest.package import Package
from ai_skills_engine.manifest.resource_record import Resource
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.registry.exclusions import (
    SKILL_MARKER,
    Item,
    check_exclusion,
    exclusion_for,
    reject_explicit,
    reject_nested,
    require_matched,
)
from ai_skills_engine.registry.path_exclusion import PathExclusion

__all__ = ["Declarations", "apply_exclusions"]


def _items(declarations: Declarations) -> Iterator[Capability | Resource]:
    """Yield every declared capability and resource across packages."""
    for package, _ in declarations:
        yield from package.capabilities
        yield from package.resources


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


def _reject_artifact_resources(
    *,
    vendor: Vendor,
    exclusions: tuple[PathExclusion, ...],
    declarations: Declarations,
) -> tuple[Item, ...]:
    """Fail when an exclusion covers a file ``artifactResources`` delivers.

    Args:
        vendor: Consumer vendor declaration.
        exclusions: Validated exclusions in manifest order.
        declarations: Packages before exclusion.

    Returns:
        Every artifact resource path, delivered whatever the exclusions say.

    Raises:
        ValueError: Naming the vendor, the exclusion and the resource path.
    """
    paths = sorted(
        {
            resource.path
            for package, _ in declarations
            if package.artifact_resources is not None
            for resource in package.artifact_resources.resources
        }
    )
    for path in paths:
        if (match := exclusion_for(path=path, exclusions=exclusions)) is not None:
            raise ValueError(
                f"vendor {vendor.id}: exclusion {match.path!r} covers {path!r}, "
                "which artifactResources declares; remove it from "
                "artifactResources instead"
            )
    return tuple((path, None) for path in paths)


def _validated_removed_ids(
    *,
    vendor: Vendor,
    publisher: str,
    found: Declarations,
    filtered: Declarations,
    excluded: set[ExcludedItem],
) -> frozenset[str]:
    """Identify removed items and reject dependencies on them.

    Args:
        vendor: Consumer vendor declaration.
        publisher: Publisher id the vendor's packages are delivered under.
        found: Packages before exclusion.
        filtered: Packages after exclusion.
        excluded: Items removed, with their covering exclusion.

    Returns:
        Fully qualified identities of removed capabilities and resources.

    Raises:
        ValueError: Naming the vendor, the exclusion, the removed capability
            or resource, and the kept capability that requires or uses it,
            or the ``artifactResources`` binding.
    """
    by_path = {item.path: item.exclusion for item in excluded}
    removed_resources: dict[str, str] = {}
    removed_capabilities: dict[str, str] = {}
    for (package, _), (kept, _) in zip(found, filtered, strict=True):
        kept_resources = {item.path for item in kept.resources}
        for resource in package.resources:
            if resource.path not in kept_resources:
                removed_resources[
                    f"{publisher}/{package.id}:resource/{resource.id}"
                ] = resource.path
        kept_paths = {item.path for item in kept.capabilities}
        for item in package.capabilities:
            if item.path in kept_paths:
                continue
            removed_capabilities[f"{publisher}/{package.id}:{item.role}/{item.id}"] = (
                item.path
            )
            projection = package.artifact_resources
            if (
                projection is not None
                and f"{item.role}/{item.id}" in projection.bindings
            ):
                raise ValueError(
                    f"vendor {vendor.id}: exclusion {by_path[item.path]!r} covers "
                    f"{item.path!r}, which artifactResources binds; remove that "
                    "binding first"
                )
    for kept, _ in filtered:
        for item in kept.capabilities:
            for selectors, removed in (
                (item.requires, removed_capabilities),
                (item.resources, removed_resources),
            ):
                if not selectors:
                    continue
                for target, path in removed.items():
                    if not any(
                        matches(selector=selector, identity=target)
                        for selector in selectors
                    ):
                        continue
                    raise ValueError(
                        f"vendor {vendor.id}: exclusion {by_path[path]!r} removes "
                        f"{target!r}, which the kept "
                        f"'{publisher}/{kept.id}:{item.role}/{item.id}' "
                        "depends on; exclude both, or drop the exclusion"
                    )
    return frozenset((*removed_capabilities, *removed_resources))


def apply_exclusions(
    *,
    vendor: Vendor,
    declarations: Sequence[tuple[Package, dict[str, str]]],
    imported: bool,
    publisher: str | None = None,
    root: Path | None = None,
    migrations: Mapping[str, str] | None = None,
    consumer: Manifest | None = None,
    inherited: tuple[ExcludedItem, ...] = (),
) -> tuple[Declarations, tuple[ExcludedItem, ...], frozenset[str]]:
    """Drop every capability and resource that a path exclusion covers.

    Args:
        vendor: Consumer vendor declaration with its exclusions.
        declarations: Mapped or imported packages with their aliases.
        imported: The packages come from the vendor's own manifest, so every
            item is excludable. Otherwise only discovered skills are.
        root: Pinned tree required for security analysis.
        migrations: Validated identity moves used when resolving dependencies.
        consumer: Importer whose local roots can require vendor items.
        inherited: Pin-wide exclusions from other mappings.
        publisher: Publisher id of the packages' identities; defaults to the
            vendor alias, as for a mapped vendor.

    Returns:
        Filtered declarations, sorted exclusion reports and removed identities.

    Raises:
        ValueError: On an invalid exclusion, one that matches nothing or only
            part of a delivered item, or one that removes an item the consumer
            mapping declares explicitly, an ``artifactResources`` file or
            binding, or a capability a kept capability requires.
    """
    found = tuple(declarations)
    exclusions = tuple(
        check_exclusion(
            path=item.path,
            reason=item.reason,
            category=item.category,
            cause=item.cause,
            label=f"vendor {vendor.id}",
        )
        for item in vendor.exclude_paths
    )
    if not exclusions and not inherited:
        return found, (), frozenset()
    paths = [item.path for item in exclusions]
    if duplicates := sorted({path for path in paths if paths.count(path) > 1}):
        raise ValueError(
            f"vendor {vendor.id}: duplicate exclude path {duplicates[0]!r}"
        )
    security: tuple[ExcludedItem, ...] = ()
    has_security = any(item.category for item in exclusions)
    exclusions = tuple(item for item in exclusions if not item.category)
    if not imported:
        explicit, non_skills = _explicit_paths(vendor=vendor, declarations=found)
        for path in sorted(explicit):
            reject_explicit(
                vendor=vendor.id,
                exclusions=exclusions,
                path=path,
                marker=None if path in non_skills else SKILL_MARKER,
            )
    artifact_files = _reject_artifact_resources(
        vendor=vendor, exclusions=exclusions, declarations=found
    )
    require_matched(
        vendor=vendor.id,
        exclusions=exclusions,
        items=((item.path, _marker(item)) for item in _items(found)),
        delivered=artifact_files,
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
    # Directory payloads also ship items declared by other packages.
    kept = dict.fromkeys((path for path, _ in artifact_files), "item")
    kept.update(
        {
            item.path: "skill" if _marker(item) == SKILL_MARKER else "item"
            for item in _items(filtered)
        }
    )
    removed = tuple(sorted(excluded))
    for entry in removed:
        reject_nested(
            vendor=vendor.id, path=entry.path, exclusion=entry.exclusion, kept=kept
        )
    removed_ids = _validated_removed_ids(
        vendor=vendor,
        publisher=publisher or vendor.id,
        found=found,
        filtered=filtered,
        excluded=excluded,
    )
    if has_security or inherited:
        if root is None:
            raise ValueError("Security exclusions require the pinned tree")
        security = security_closures(
            vendor=vendor,
            publisher=publisher or vendor.id,
            declarations=filtered,
            root=root,
            imported=imported,
            migrations=migrations or {},
            consumer=consumer,
            inherited=inherited,
        )
        unsafe = {row.path for row in security}
        removed_ids |= frozenset(
            identity for row in security for identity in row.identities
        )
        filtered = tuple(
            (secure_package(package, unsafe), aliases) for package, aliases in filtered
        )
    return filtered, tuple(sorted((*removed, *security))), removed_ids
