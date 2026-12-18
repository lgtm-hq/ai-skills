"""Subtractive filtering: pure set membership over embedded artifact data.

``kept = inventory - excluded packages - excluded capabilities - denied
origins``. A kept capability whose precomputed closure (capabilities and
resources, including its own ``_shared/`` copies) meets the removed set fails
the whole selection. The result depends only on the inventory and the
selectors; nothing is resolved.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from ai_skills_engine.install.chain import dependency_chain
from ai_skills_engine.install.deny import denied
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.inventory import Inventory
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.selectors import DenyRule, Selector, SelectorKind
from ai_skills_engine.manifest.policy import requirement_reason, role_block_reason
from ai_skills_engine.trust.evaluate import evaluate
from ai_skills_engine.trust.surface import EXECUTABLE


@dataclass(frozen=True)
class Violation:
    """A kept capability that needs a removed capability or resource.

    Attributes:
        capability: Kept capability.
        target: Removed member of its closure.
        chain: Diagnostic path from ``capability`` to ``target``.
        reason: Why ``target`` was removed.
    """

    capability: str
    target: str
    chain: tuple[str, ...]
    reason: str


class ClosureError(InstallError):
    """The selection removes something a kept capability requires.

    The message renders every violation with its chain and the extra excludes
    that make the selection valid.

    Args:
        violations: Sorted violations.
        removed: Filter decisions retained for read-only plan diagnostics.
    """

    def __init__(
        self, violations: tuple[Violation, ...], *, removed: Mapping[str, str]
    ) -> None:
        self.removed = removed
        self.violations = violations
        self.suggestions = tuple(
            sorted({f"capability:{item.capability}" for item in violations})
        )
        lines = ["selection removes what kept capabilities require:"]
        lines += [
            f"  {' -> '.join(item.chain)} ({item.target} {item.reason})"
            for item in violations
        ]
        lines.append("add these excludes to make the selection valid:")
        lines += [f"  --exclude {item}" for item in self.suggestions]
        super().__init__("\n".join(lines))


@dataclass(frozen=True)
class FilterResult:
    """Kept and removed IDs.

    Attributes:
        capabilities: Kept capability IDs, sorted.
        resources: Resource IDs in kept closures, sorted.
        removed: Removed capability and resource IDs with their reasons.
    """

    capabilities: tuple[str, ...]
    resources: tuple[str, ...]
    removed: Mapping[str, str]


def _removed(
    inventory: Inventory,
    excludes: frozenset[Selector],
    rules: tuple[DenyRule, ...],
    policy: Policy,
) -> dict[str, str]:
    """Compute removed IDs and the first reason for each.

    Args:
        inventory: Merged inventory.
        excludes: Capability and package excludes.
        rules: Origin denies from every source.
        policy: Additional allow constraints.

    Returns:
        Removed capability and resource IDs mapped to reasons.
    """
    removed: dict[str, str] = {}
    roles, allows = policy.roles, policy.allows
    for key, record in inventory.capabilities.items():
        package = Selector(kind=SelectorKind.PACKAGE, id=record["package"])
        capability = Selector(kind=SelectorKind.CAPABILITY, id=key)
        hit = denied(record["lineage"], subject=key, rules=rules, allows=allows)
        if capability in excludes or package in excludes:
            selector = capability if capability in excludes else package
            removed[key] = f"excluded by {selector}"
        elif hit is not None:
            prefix = "policy-blocked: " if record["role"] in EXECUTABLE else ""
            removed[key] = prefix + hit.reason()
        elif roles is not None and record["role"] not in roles:
            removed[key] = "policy-blocked: " + role_block_reason(
                role=record["role"], rules=policy.role_rules(record["role"])
            )
        elif record["role"] in EXECUTABLE:
            reason, _ = evaluate(record=record, policy=policy)
            if reason:
                removed[key] = f"policy-blocked: {reason}"
    for key, copies in inventory.copies.items():
        owner = inventory.resource_packages.get(key)
        hits = [
            denied(copy["lineage"], subject=key, rules=rules, allows=allows)
            for copy in copies
        ]
        hit = next((item for item in hits if item is not None), None)
        if owner and Selector(kind=SelectorKind.PACKAGE, id=owner) in excludes:
            removed[key] = f"excluded by package:{owner}"
        elif hit is not None:
            removed[key] = hit.reason()
    return removed


def filter_inventory(
    inventory: Inventory,
    *,
    excludes: Iterable[Selector],
    denies: Iterable[DenyRule],
    policy: Policy | None = None,
) -> FilterResult:
    """Subtract excludes and denies, then check every kept closure.

    Args:
        inventory: Merged, checked inventory.
        excludes: Capability and package excludes.
        denies: Consumer origin denies.
        policy: Organization restrictions to apply before closure checking.

    Returns:
        Kept and removed sets.

    Raises:
        ClosureError: If a kept capability needs a removed ID.
    """
    policy = policy or Policy()
    removed = _removed(
        inventory,
        frozenset(excludes),
        tuple(sorted(set(denies) | set(policy.denies))),
        policy,
    )
    kept = sorted(key for key in inventory.capabilities if key not in removed)
    # Install selects whole packages, so every capability arrives by default:
    # one that requires a role the consumer blocks is left out and reported
    # with the blocking rules, instead of failing the whole selection.
    role_blocked = {
        key: reason.removeprefix("policy-blocked: ")
        for key, reason in removed.items()
        if key in inventory.capabilities
        and policy.role_rules(inventory.capabilities[key]["role"])
        and reason.startswith("policy-blocked: role ")
    }
    for key in list(kept):
        blocked = {
            target: role_blocked[target]
            for target in inventory.closure(key)[0]
            if target in role_blocked
        }
        if blocked:
            removed[key] = "policy-blocked: " + requirement_reason(blocked=blocked)
            kept.remove(key)
    violations = []
    for key in kept:
        capabilities, resources = inventory.closure(key)
        own = {item["id"] for item in inventory.capabilities[key]["resources"]}
        for target in sorted((capabilities | resources | own) & removed.keys()):
            violations.append(
                Violation(
                    capability=key,
                    target=target,
                    chain=dependency_chain(inventory, key, target),
                    reason=removed[target],
                )
            )
    if violations:
        raise ClosureError(tuple(violations), removed=removed)
    # Resources are delivered only as dependencies, as the builder selects them.
    needed = {item for key in kept for item in inventory.closure(key)[1]}
    return FilterResult(
        capabilities=tuple(kept),
        resources=tuple(sorted(needed)),
        removed=dict(sorted(removed.items())),
    )
