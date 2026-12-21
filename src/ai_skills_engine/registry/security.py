"""Apply the inventory's security decision before any compatibility copy."""

from dataclasses import replace
from pathlib import Path, PurePosixPath

from ai_skills_engine.manifest.mapped_package import MappedPackage
from ai_skills_engine.manifest.mapping import VendorMapping
from ai_skills_engine.manifest.vendor import Vendor as ManifestVendor
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.registry.vendor_plugin import VendorPlugin


def resolve_security(vendor: Vendor, root: Path) -> Vendor:
    """Discover the same original slices as inventory, across all plugins.

    Args:
        vendor: Registry declaration.
        root: Validated source tree.

    Returns:
        Vendor carrying the closure for each security rule.
    """
    from ai_skills_engine.inventory.exclusions import apply_exclusions
    from ai_skills_engine.inventory.mapping import mapped_packages

    if not any(rule.category for rule in vendor.exclude):
        return vendor
    packages = tuple(
        MappedPackage(
            id=plugin.id,
            skills_root=plugin.skills_root,
            skills="*" if isinstance(plugin.skills, str) else plugin.skills,
            extra_files=plugin.extra_files,
            extra_skills=plugin.extra_skills,
            agents=plugin.agents,
            rename_skills=dict(plugin.rename_skills),
        )
        for plugin in vendor.plugins
    )
    declaration = ManifestVendor(
        id=vendor.id,
        repo=vendor.repo,
        sha=vendor.sha,
        mapping=vendor.security_mapping
        or VendorMapping(skill_roots=vendor.skill_roots, packages=packages),
        exclude=vendor.exclude,
        ingest_limits=vendor.ingest_limits,
    )
    _, rows, _ = apply_exclusions(
        vendor=declaration,
        declarations=mapped_packages(vendor=declaration, root=root),
        imported=False,
        root=root,
    )
    return replace(
        vendor,
        security=tuple(
            (item.exclusion, item.path) for item in rows if item.category == "security"
        ),
    )


def filtered_plugin(vendor: Vendor, plugin: VendorPlugin) -> VendorPlugin:
    """Filter explicit copy paths and their generated host declarations.

    Args:
        vendor: Resolved registry entry.
        plugin: Original plugin slice.

    Returns:
        Slice without excluded explicit items. Discovery checks each actual path.
    """
    if not vendor.security:
        return plugin
    blocked = set(vendor.blocked)
    # A rename belongs to this slice's selectors, never to a same-named
    # skill in an unrelated root.
    excluded_skills = blocked.intersection(plugin.extra_skills)
    if plugin.skills == "*":
        excluded_skills.update(
            path
            for path in blocked
            if any(
                parent.full_match(plugin.skills_root)
                for parent in PurePosixPath(path).parents
            )
        )
    else:
        excluded_skills.update(
            f"{plugin.skills_root}/{selector}"
            for selector in plugin.skills
            if f"{plugin.skills_root}/{selector}" in blocked
        )
    names = {PurePosixPath(path).name for path in excluded_skills}
    return replace(
        plugin,
        skills=(
            "*"
            if plugin.skills == "*"
            else tuple(
                s for s in plugin.skills if f"{plugin.skills_root}/{s}" not in blocked
            )
        ),
        agents=tuple(s for s in plugin.agents if f"agents/{s}.md" not in blocked),
        extra_skills=tuple(s for s in plugin.extra_skills if s not in blocked),
        extra_files=tuple(s for s in plugin.extra_files if s not in blocked),
        rename_skills=tuple(
            pair for pair in plugin.rename_skills if pair[0] not in names
        ),
    )
