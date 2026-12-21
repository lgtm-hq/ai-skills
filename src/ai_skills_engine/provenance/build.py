"""Construct lineage at the inventory boundary, recursively resolving explicit pins."""

from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from ai_skills_engine.inventory.capability import Capability
from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.inventory.model import Inventory
from ai_skills_engine.inventory.resource_record import Resource
from ai_skills_engine.inventory.security import copy_closures
from ai_skills_engine.manifest.diagnostic import Diagnostic
from ai_skills_engine.manifest.identity import matches
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.manifest.migrations import migrate
from ai_skills_engine.manifest.model import Manifest
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.provenance.context import Context, origin_locator
from ai_skills_engine.provenance.diagnose import diagnose
from ai_skills_engine.provenance.edges import bind_exports
from ai_skills_engine.provenance.exports import merge_imports, publish_exports
from ai_skills_engine.provenance.ingest import ingest
from ai_skills_engine.provenance.publisher import bind_local, metadata
from ai_skills_engine.provenance.resources import recheck_resources

_PROVISIONAL_FINDINGS = {
    "inventory.unknown-requires",
    "inventory.unknown-related",
    "inventory.unknown-resources",
    "inventory.non-imported-requires",
    "inventory.undeclared-resource",
}


def _local_callers(
    manifest: Manifest,
    excluded: list[ExcludedItem],
    migrations: dict[str, str],
    observed: set[str],
) -> list[ExcludedItem]:
    """Translate blocked imports to seeds for the publisher's local graph.

    Args:
        manifest: Publisher declarations before resolving external edges.
        excluded: Security decisions visible at this import boundary.
        migrations: Validated identity moves.
        observed: Live identities before lineage removal.

    Returns:
        Local callers of excluded capabilities and resources.
    """
    targets = [
        (identity, row)
        for row in excluded
        if row.category == "security"
        for identity in row.identities
        if not identity.startswith(manifest.publisher.id + "/")
    ]
    if not targets:
        return []
    known = observed | {identity for identity, _ in targets}
    callers: set[ExcludedItem] = set()
    for package in manifest.packages:
        for cap in package.capabilities:
            for selector in (*cap.requires, *cap.resources):
                target = migrate(
                    selector=selector, migrations=migrations, identities=known
                )
                callers.update(
                    replace(row, path=cap.path)
                    for identity, row in targets
                    if matches(selector=target, identity=identity)
                )
    return sorted(callers)


def build_inventory(
    *,
    inventory: Inventory,
    excluded_ids: frozenset[str],
    ingest_vendor: Vendor | None,
    root: Path,
    roots: Mapping[str, Path],
    manifest: Manifest,
    context: Context,
    fetch_vendors: bool,
    selection_candidates: bool,
) -> Inventory:
    """Attach local chains, authenticate indexes and append every recursive export.

    Args:
        inventory: Raw direct inventory with all rejection/edge evidence.
        excluded_ids: Local identities removed by the importing vendor policy.
        ingest_vendor: Import policy for the current publisher, if pinned.
        root: Current publisher snapshot.
        roots: Direct and slash-qualified nested vendor aliases.
        manifest: Current publication declarations.
        context: Expected pinned identity and final consumer policy.
        fetch_vendors: Whether explicit pinned acquisition is authorized.
        selection_candidates: Retain the final consumer's vetoed candidates.

    Returns:
        Deterministic inventory retaining provenance and acquisition failures.
    """
    from ai_skills_engine.inventory.load import _load_inventory

    findings = list(inventory.diagnostics)
    strict = bool(
        context.policy
        and context.policy.provenance
        and context.policy.provenance.mode == "strict"
    )
    try:
        declared = ingest(root=root, context=context)
    except (OSError, TypeError, ValueError) as error:
        declared = ()
        findings.append(
            Diagnostic(
                "provenance.unverifiable-lineage",
                "lineage",
                str(error).replace(str(root), "."),
                warning=not strict,
            )
        )
    document = read_document(root / "ai-skills.yaml")
    migrations, statements = metadata(
        document=document, publisher=manifest.publisher.id
    )
    statements = (*statements, *context.attestations)
    records: tuple[Capability | Resource, ...] = (
        *inventory.capabilities,
        *inventory.resources,
    )
    own = {
        str(item.id)
        for item in records
        if item.id.package.publisher == manifest.publisher.id
    }
    identities = tuple(str(item.id) for item in records) + tuple(
        map(str, inventory.rejected)
    )
    caps = {
        str(item.id): (
            bind_local(
                record=item,
                context=context,
                declared=declared,
                identities=identities,
                migrations=migrations,
                statements=statements,
                findings=findings,
                strict=strict,
            )
            if str(item.id) in own
            else item
        )
        for item in inventory.capabilities
    }
    resources = {
        str(item.id): (
            bind_local(
                record=item,
                context=context,
                declared=declared,
                identities=identities,
                migrations=migrations,
                statements=statements,
                findings=findings,
                strict=strict,
            )
            if str(item.id) in own
            else item
        )
        for item in inventory.resources
    }
    excluded = list(inventory.excluded)
    security_paths = set(inventory.security_paths)
    blocked = context.security.blocked
    origins = {
        vendor.id: (origin_locator(vendor.repo).casefold(), vendor.sha)
        for vendor in manifest.vendors
    }
    for row in inventory.excluded:
        if row.category == "security":
            blocked.setdefault((*origins[row.vendor], row.path), row)
    rejected = set(inventory.rejected)
    unresolved = set(inventory.unresolved_edges)
    recursive_sources: set[str] = set()
    source_scoped: set[str] = set()
    children: list[tuple[Vendor, Path, Inventory]] = []
    for vendor in manifest.vendors:
        vendor_root = roots.get(vendor.id)
        if vendor_root is None:
            if context.ancestors:
                findings.append(
                    Diagnostic(
                        "provenance.unverifiable-lineage",
                        f"vendor:{vendor.id}",
                        f"Pinned input {vendor.repo}@{vendor.sha} unavailable "
                        "for recursive provenance",
                        warning=not strict,
                    )
                )
            continue
        nested_roots = {
            key.removeprefix(vendor.id + "/"): value
            for key, value in roots.items()
            if key.startswith(vendor.id + "/")
        }
        imported_context = replace(
            context,
            importer=manifest,
            origin=origin_locator(vendor.repo),
            rev=vendor.sha,
            ancestors=(*context.ancestors, (context.origin, context.rev)),
        )
        if (
            imported_context.origin,
            imported_context.rev,
        ) in imported_context.ancestors or len(imported_context.ancestors) > 64:
            findings.append(
                Diagnostic(
                    "provenance.reexport-cycle",
                    f"vendor:{vendor.id}",
                    "Re-export cycle: "
                    + " -> ".join(
                        origin
                        for origin, _ in (
                            *imported_context.ancestors,
                            (imported_context.origin, imported_context.rev),
                        )
                    ),
                )
            )
            continue
        if not (vendor_root / "ai-skills.yaml").is_file():
            mapped_migrations, mapped_statements = metadata(
                document=document, publisher=vendor.id
            )
            try:
                imported_chains = ingest(root=vendor_root, context=imported_context)
            except (OSError, TypeError, ValueError) as error:
                imported_chains = ()
                findings.append(
                    Diagnostic(
                        "provenance.unverifiable-lineage",
                        f"vendor:{vendor.id}",
                        str(error).replace(str(vendor_root), vendor.id),
                        warning=not strict,
                    )
                )

            for key, record in tuple(caps.items()):
                if record.id.package.publisher == vendor.id:
                    caps[key] = bind_local(
                        record=record,
                        context=imported_context,
                        declared=imported_chains,
                        identities=identities,
                        migrations=mapped_migrations,
                        statements=(*mapped_statements, *context.attestations),
                        findings=findings,
                        strict=strict,
                    )
                    source_scoped.add(key)
            for key, resource in tuple(resources.items()):
                if resource.id.package.publisher == vendor.id:
                    resources[key] = bind_local(
                        record=resource,
                        context=imported_context,
                        declared=imported_chains,
                        identities=identities,
                        migrations=mapped_migrations,
                        statements=(*mapped_statements, *context.attestations),
                        findings=findings,
                        strict=strict,
                    )
                    source_scoped.add(key)
            continue
        child = _load_inventory(
            root=vendor_root,
            vendor_roots=nested_roots,
            fetch_vendors=fetch_vendors,
            selection_candidates=True,
            identity_migrations={},
            context=imported_context,
            ingest_vendor=vendor,
            security=context.security,
        )
        children.append((vendor, vendor_root, child))
        security_paths.update(child.security_paths)

    # Every sibling has now contributed its restrictions, including paths
    # outside its exports. Only exported identities enter the selector scope.
    for vendor, vendor_root, child in children:
        child_doc = read_document(vendor_root / "ai-skills.yaml")
        publisher = child_doc["publisher"]["id"]
        exports = {
            value if "/" in value else publisher + "/" + value
            for value in child_doc.get("exports", ())
        }
        for row in child.excluded:
            if row.category != "security":
                continue
            exported = tuple(
                key
                for key in row.identities
                if key.startswith(publisher + "/") or key.partition(":")[0] in exports
            )
            for key in exported:
                # The direct pass saw local copies before their lineage was bound.
                if key.startswith(publisher + "/"):
                    caps.pop(key, None)
                    resources.pop(key, None)
            if exported:
                excluded.append(replace(row, vendor=vendor.id, identities=exported))
        merged_sources = merge_imports(
            table=caps,
            records=child.capabilities,
            publisher=publisher,
            exports=exports,
            vendor=vendor,
            findings=findings,
            selection_candidates=selection_candidates,
        )
        merged_resources = merge_imports(
            table=resources,
            records=child.resources,
            publisher=publisher,
            exports=exports,
            vendor=vendor,
            findings=findings,
            selection_candidates=selection_candidates,
        )
        source_scoped.update(merged_sources | merged_resources)
        # The recursive pass sees the publisher's pins and validated identity
        # migrations. Replace provisional direct evidence once per source;
        # subsequent compatible inputs contribute additional edge evidence.
        replaced_sources = merged_sources - recursive_sources
        recursive_sources.update(merged_sources)
        findings = [
            item
            for item in findings
            if not (
                item.location in replaced_sources and item.code in _PROVISIONAL_FINDINGS
            )
        ]
        findings.extend(child.diagnostics)
        rejected.update(
            item
            for item in child.rejected
            if item.package.publisher == publisher or str(item.package) in exports
        )
        unresolved = {
            edge for edge in unresolved if str(edge.source) not in replaced_sources
        } | {
            edge
            for edge in child.unresolved_edges
            if str(edge.source) in merged_sources
        }
    exports = {
        value if "/" in value else manifest.publisher.id + "/" + value
        for value in manifest.exports
    }
    publish_exports(
        table=caps,
        root=root,
        publisher=manifest.publisher.id,
        exports=exports,
        context=context,
        declared=declared,
        findings=findings,
        strict=strict,
        vendors=manifest.vendors,
    )
    publish_exports(
        table=resources,
        root=root,
        publisher=manifest.publisher.id,
        exports=exports,
        context=context,
        declared=declared,
        findings=findings,
        strict=strict,
        vendors=manifest.vendors,
    )
    observed = {*caps, *resources}
    published_records: tuple[Capability | Resource, ...] = (
        *caps.values(),
        *resources.values(),
    )
    # A publisher can materialize a blocked ancestor under a new path or ID.
    # Check every chain after merging so a second route cannot restore it.
    copies: list[ExcludedItem] = []
    retired = {origin_locator(repo) for repo in context.security.retired}
    if blocked or retired:
        for item in published_records:
            for chain in item.lineage:
                for hop in chain.lineage:
                    if hop.origin.casefold() in retired:
                        raise ValueError(
                            f"Vendor policy forbids retired origin {hop.origin}"
                        )
            causes = {
                blocked[coordinate]
                for chain in item.lineage
                for hop in chain.lineage
                if hop.rev
                and (coordinate := (hop.origin.casefold(), hop.rev, hop.path))
                in blocked
            }
            if causes:
                key = str(item.id)
                if key in own:
                    copies.extend(
                        replace(cause, path=str(item.source_path)) for cause in causes
                    )
                    continue
                caps.pop(key, None)
                resources.pop(key, None)
                excluded.extend(
                    replace(cause, identities=(key,)) for cause in sorted(causes)
                )
    moves = {**migrations, **dict(context.migrations)}
    copies.extend(_local_callers(manifest, excluded, moves, observed))
    if copies:
        removed = copy_closures(
            copies=tuple(copies),
            vendor=ingest_vendor,
            publisher=manifest.publisher.id,
            packages=manifest.packages,
            root=root,
            migrations=moves,
        )
        excluded.extend(removed)
        paths = {row.path for row in removed}
        for row in removed:
            for key in row.identities:
                caps.pop(key, None)
                resources.pop(key, None)
        if context.rev:
            for row in removed:
                blocked.setdefault(
                    (context.origin.casefold(), context.rev, row.path), row
                )
                security_paths.add((context.origin, context.rev, row.path))
        for key in own & caps.keys():
            caps[key] = replace(
                caps[key],
                security_paths=tuple(sorted(paths.union(caps[key].security_paths))),
            )
    # A removed source has no outgoing edges to bind in this or a parent pass.
    omitted = {
        key for row in excluded if row.category == "security" for key in row.identities
    } - caps.keys()
    unresolved = {edge for edge in unresolved if str(edge.source) not in omitted}
    findings = [
        item
        for item in findings
        if item.location not in omitted or item.code not in _PROVISIONAL_FINDINGS
    ]
    consumed = {
        hop.renamed_from
        for item in published_records
        for chain in item.lineage
        for hop in chain.lineage
    }
    accounted_for = observed | consumed | excluded_ids
    for chain in declared:
        if chain.id not in accounted_for:
            findings.append(
                Diagnostic(
                    "provenance.unverifiable-lineage",
                    chain.id,
                    "Index identity has no shipped payload",
                    warning=not strict,
                )
            )
    result = bind_exports(
        replace(
            inventory,
            capabilities=tuple(sorted(caps.values(), key=lambda item: str(item.id))),
            resources=tuple(sorted(resources.values(), key=lambda item: str(item.id))),
            excluded=tuple(excluded),
            security_paths=tuple(sorted(security_paths)),
            rejected=tuple(sorted(rejected, key=str)),
            unresolved_edges=tuple(
                sorted(
                    unresolved,
                    key=lambda item: (str(item.source), item.field, item.target),
                )
            ),
            diagnostics=tuple(findings),
        )
    )
    result = recheck_resources(inventory=result, root=root, own=own, context=context)
    resolved_records: tuple[Capability | Resource, ...] = (
        *result.capabilities,
        *result.resources,
    )
    shipped = tuple(
        item
        for item in resolved_records
        if str(item.id) in own or str(item.id.package) in exports
    )
    findings = [
        *result.diagnostics,
        *diagnose(
            records=shipped,
            vendors=manifest.vendors,
            roots=roots,
            context=context,
            resources=result.resources,
            source_scoped=frozenset(source_scoped - own),
        ),
    ]
    return replace(
        result,
        diagnostics=tuple(
            sorted(
                set(findings),
                key=lambda item: (item.location, item.code, item.message, item.warning),
            )
        ),
    )
