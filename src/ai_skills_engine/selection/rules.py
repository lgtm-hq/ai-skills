"""Pure dependency-aware selection over a complete pinned inventory."""

from collections.abc import Mapping

from ai_skills_engine.inventory.capability_id import CapabilityId
from ai_skills_engine.inventory.model import Inventory
from ai_skills_engine.manifest.overrides import Overrides
from ai_skills_engine.manifest.policy import (
    Policy,
    requirement_reason,
    role_block_reason,
)
from ai_skills_engine.selection.closure import closure, dependency_chain
from ai_skills_engine.selection.cycles import strongly_connected
from ai_skills_engine.selection.deny import deny_matches
from ai_skills_engine.selection.deny_subject import DenySubject
from ai_skills_engine.selection.diagnostic import SelectionDiagnostic
from ai_skills_engine.selection.entry import SelectionEntry
from ai_skills_engine.selection.model import SelectionResult
from ai_skills_engine.selection.namespace import check_namespace, names_and_skips
from ai_skills_engine.selection.scope import SelectionScope
from ai_skills_engine.selection.selectors import resolve_selectors
from ai_skills_engine.selection.state import State


def select(
    inventory: Inventory,
    *,
    scopes: tuple[SelectionScope, ...] | None = None,
    policy: Policy | None = None,
    overrides: Overrides | None = None,
    migrations: Mapping[str, str] | None = None,
    policy_source: str = "the consumer manifest",
) -> SelectionResult:
    """Resolve roots, closure, vetoes, advisory edges and namespace conflicts.

    Args:
        inventory: Complete candidate records, never a prefiltered import.
        scopes: Consumer package/vendor includes and excludes; None selects all.
        policy: Consumer-owned role constraints and origin denies.
        overrides: Explicit collision and migration declarations.
        migrations: Additional validated publisher-local identity migrations.
        policy_source: Where ``policy`` was declared, named in role findings.

    Returns:
        Every input identity with its disposition and deterministic diagnostics.
        An invalid result preserves the requested roots and failure evidence.
    """
    caps = {str(item.id): item for item in inventory.capabilities}
    resources = {str(item.id): item for item in inventory.resources}
    all_ids = set(caps) | set(resources)
    rejected = {str(identity) for identity in inventory.rejected}
    capability_ids = {item.id for item in inventory.capabilities} | {
        identity
        for identity in inventory.rejected
        if isinstance(identity, CapabilityId)
    }
    candidate_caps = {str(identity) for identity in capability_ids}
    known_ids = all_ids | rejected
    candidate_resources = known_ids - candidate_caps
    if scopes is None:
        scopes = (
            SelectionScope(location="inventory", members=tuple(sorted(known_ids))),
        )
    migration_map = dict(migrations or {})
    migration_map.update(
        {item.from_: item.to for item in overrides.migrations} if overrides else {}
    )
    roots, excluded, findings = resolve_selectors(
        scopes=scopes,
        capabilities=candidate_caps,
        migrations=migration_map,
        identities=known_ids,
    )
    names, skips, reserved, namespace_findings = names_and_skips(
        capabilities=caps,
        capability_ids=candidate_caps,
        overrides=overrides,
        migrations=migration_map,
        identities=known_ids,
    )
    findings.extend(namespace_findings)
    excluded.update({identity: "overrides.collisions: skip" for identity in skips})
    subjects = {
        key: DenySubject(
            id=key,
            origin=item.origin,
            lineage=tuple(
                hop.origin for chain in item.lineage for hop in chain.lineage
            ),
        )
        for key, item in resources.items()
    }
    subjects.update(
        {
            key: DenySubject(
                id=key,
                origin=item.origin,
                lineage=tuple(
                    hop.origin for chain in item.lineage for hop in chain.lineage
                ),
                resources=tuple(
                    subjects[str(target)]
                    for target in item.resources
                    if str(target) in subjects
                ),
            )
            for key, item in caps.items()
        }
    )
    denies = {
        key: match
        for key, subject in subjects.items()
        if (match := deny_matches(capability=subject, policy=policy)) is not None
    }
    blocked: dict[str, tuple[State, str]] = {
        key: (State.EXCLUDED, reason) for key, reason in excluded.items()
    }
    allowed_roles = policy.allowed_roles if policy else None
    role_blocked: dict[str, str] = {}
    for identity in capability_ids:
        if allowed_roles is not None and identity.role not in allowed_roles:
            reason = role_block_reason(
                role=identity.role, rules=((policy_source, allowed_roles),)
            )
            role_blocked[str(identity)] = reason
            blocked[str(identity)] = (State.UNSUPPORTED, reason)
    for key, match in denies.items():
        if len(match.chain) == 1:
            blocked[key] = (
                State.DENIED,
                f"policy.deny.origins: {match.selector} (origin {match.origin})",
            )
    requires = {
        key: tuple(sorted(str(target) for target in item.requires))
        for key, item in caps.items()
    }
    graph = {
        key: tuple(
            sorted((*requires[key], *(str(target) for target in item.resources)))
        )
        for key, item in caps.items()
    }
    for edge in inventory.unresolved_edges:
        if edge.field != "related":
            source = str(edge.source)
            graph[source] = tuple(sorted({*graph.get(source, ()), edge.target}))
    # A root that only arrives by default (a whole vendor, package or glob)
    # and requires a role the consumer blocks is left out with a warning; an
    # exact capability include keeps the hard error below.
    vetoed = set(blocked)
    for root, how in sorted(roots.items()):
        if root in vetoed or _named_exactly(how):
            continue
        reach = closure(graph=graph, roots=(root,), blocked=vetoed)
        needed = {key: role_blocked[key] for key in reach if key in role_blocked}
        if not needed:
            continue
        why = requirement_reason(blocked=needed)
        blocked[root] = (State.UNSUPPORTED, why)
        findings.append(
            SelectionDiagnostic(
                code="selection.default-requires-blocked-role",
                location=root,
                message=f"{root} left out of {how}: {why}",
                chain=(root,),
                fix=(
                    f"Allow the role in policy.roles, exclude {root}, or include "
                    f"it by its exact ID to make this an error."
                ),
                warning=True,
            )
        )
    parents = closure(
        graph=graph, roots=set(roots) - set(blocked), blocked=set(blocked)
    )
    kept = set(parents) - set(blocked)
    for key in sorted(kept & set(denies)):
        match = denies[key]
        if len(match.chain) > 1:
            findings.append(
                SelectionDiagnostic(
                    code="selection.required-denied",
                    location=key,
                    message=(
                        f"{key} requires denied resource {match.chain[-1]} "
                        f"(origin {match.origin})"
                    ),
                    chain=(
                        *dependency_chain(parents=parents, target=key),
                        *match.chain[1:],
                    ),
                    fix=f"Exclude {key} or remove its denied resource dependency.",
                )
            )
    components: dict[str, tuple[str, ...]] = {}
    for component in strongly_connected(requires):
        if len(component) > 1:
            ordered = tuple(sorted(component))
            components.update(dict.fromkeys(component, ordered))
    for target in sorted(parents):
        if target in blocked:
            chain = dependency_chain(parents=parents, target=target)
            state, reason = blocked[target]
            verb = "requires" if len(chain) <= 2 else "transitively requires"
            findings.append(
                SelectionDiagnostic(
                    code=f"selection.required-{state}",
                    location=target,
                    message=f"{chain[0]} {verb} {target}, {reason}",
                    chain=chain,
                    fix=(
                        f"Also exclude {chain[0]}, or remove the blocking "
                        f"declaration for {target}."
                    ),
                    cycle=components.get(target, ()),
                )
            )
        elif target not in all_ids:
            chain = dependency_chain(parents=parents, target=target)
            findings.append(
                SelectionDiagnostic(
                    code="selection.required-missing",
                    location=target,
                    message=(
                        f"Required target {target} is absent from the pinned "
                        f"inventory"
                    ),
                    chain=chain,
                    fix=(
                        f"Restore the declared capability/resource {target} to "
                        f"vendor mapping/ingest, or exclude {chain[0]}."
                    ),
                )
            )
    # Trim payloads and required-edge failures only with trusted source evidence.
    # Unknown identities, duplicates and structural/acquisition failures stay fatal.
    for item in inventory.diagnostics:
        if item.code == "inventory.unknown-related":
            continue  # Structured targets below produce directional warnings.
        if (
            item.code
            in {
                "inventory.unknown-requires",
                "inventory.unknown-resources",
                "inventory.non-imported-requires",
            }
            and item.location in caps
            and item.location not in kept
        ):
            continue
        if (
            item.code
            in {
                "inventory.invalid-payload",
                "inventory.invalid-resource",
                "inventory.invalid-host-attribute",
                "inventory.undeclared-resource",
            }
            and item.location in known_ids
            and item.location not in kept
        ):
            continue
        chain = dependency_chain(parents=parents, target=item.location) or (
            item.location,
        )
        if item.code in {
            "inventory.unknown-requires",
            "inventory.unknown-resources",
            "inventory.non-imported-requires",
        }:
            chain = (*chain, item.message.rsplit(": ", 1)[-1])
        findings.append(
            SelectionDiagnostic(
                code=item.code,
                location=item.location,
                message=item.message,
                chain=chain,
                fix=(
                    "Repair the manifest/mapping or supply the complete "
                    "offline input before planning."
                ),
                warning=item.warning,
            )
        )
    related = {
        (key, str(target)) for key, item in caps.items() for target in item.related
    }
    related.update(
        (str(edge.source), edge.target)
        for edge in inventory.unresolved_edges
        if edge.field == "related"
    )
    for item in inventory.diagnostics:
        if item.code == "inventory.undeclared-mention" and item.message.startswith(
            "Mention of "
        ):
            related.add(
                (
                    item.location,
                    item.message.removeprefix("Mention of ").split(" without", 1)[0],
                )
            )
    dangling = tuple(
        sorted(
            (source, target)
            for source, target in related
            if source in kept and target not in kept
        )
    )
    for source, target in dangling:
        findings.append(
            SelectionDiagnostic(
                code="selection.dangling-related",
                location=source,
                message=(
                    f"{source} mentions missing {target}; related does not "
                    f"expand selection"
                ),
                chain=(*dependency_chain(parents=parents, target=source), target),
                fix=(
                    f"Select {target}, remove the advisory reference, or "
                    f"declare requires if invocation is necessary."
                ),
                warning=True,
            )
        )
    namespace, conflicts = check_namespace(
        capabilities=caps,
        names=names,
        kept=kept & set(caps),
        reserved=reserved,
        parents=parents,
    )
    findings.extend(conflicts)

    def entry(key: str) -> SelectionEntry:
        """Explain each record, preserving the highest-precedence veto."""
        chain = dependency_chain(parents=parents, target=key)
        state, reason = blocked.get(
            key,
            (
                State.EXCLUDED,
                "not included" if key in candidate_caps else "unused resource",
            ),
        )
        if key in kept:
            state = State.SELECTED if key in roots else State.PULLED_IN
            reason = roots[key] if key in roots else f"required by {parents[key]}"
            if key in denies:
                state = State.DENIED
                reason = (
                    f"required resource denied by policy.deny.origins: "
                    f"{denies[key].selector}"
                )
            elif key in rejected:
                reason += "; payload rejected by inventory (plan invalid)"
        return SelectionEntry(
            id=key,
            state=state,
            reason=reason,
            chain=chain or ((key,) if key in roots else ()),
            names=names.get(key, ()),
            lineage=(
                caps[key].lineage
                if key in caps
                else resources[key].lineage if key in resources else ()
            ),
        )

    return SelectionResult(
        capabilities=tuple(entry(key) for key in sorted(candidate_caps)),
        resources=tuple(entry(key) for key in sorted(candidate_resources)),
        diagnostics=tuple(
            sorted(
                findings,
                key=lambda item: (item.location, item.code, item.chain, item.message),
            )
        ),
        dangling_related=dangling,
        namespace=namespace,
    )


def _named_exactly(how: str) -> bool:
    """Tell whether a root came from an include naming that exact capability.

    Args:
        how: Root reason from selector resolution.

    Returns:
        False for default includes, package selectors and globs.
    """
    selector = how.removeprefix("include: ")
    return (
        how.startswith("include: ")
        and ":" in selector
        and not any(char in selector for char in "*?[")
    )
