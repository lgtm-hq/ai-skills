"""Internal recursion state, always carrying the final consumer's policy."""

from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from ai_skills_engine.manifest.model import Manifest
from ai_skills_engine.manifest.policy import Policy
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.provenance.authorship import Authorship
from ai_skills_engine.registry.path_exclusion import PathExclusion

if TYPE_CHECKING:
    from ai_skills_engine.inventory.excluded_item import ExcludedItem


@dataclass
class ImportSecurity:
    """Accumulated restrictions shared by all routes in one inventory load."""

    retired: set[str] = field(default_factory=set)
    rules: dict[tuple[str, str], dict[str, PathExclusion]] = field(default_factory=dict)
    blocked: dict[tuple[str, str, str], "ExcludedItem"] = field(default_factory=dict)

    def size(self) -> int:
        """Count distinct restrictions, including callers and materialized copies."""
        return (
            len(self.retired) + sum(map(len, self.rules.values())) + len(self.blocked)
        )

    def observe(self, manifest: Manifest) -> None:
        """Collect restrictions independently of package exports and selectors.

        Args:
            manifest: Validated declaration at any depth.
        """
        self.retired.update(row.repo.casefold() for row in manifest.retired_vendors)
        for vendor in manifest.vendors:
            for rule in vendor.exclude_paths:
                if rule.category == "security":
                    pin = (vendor.repo.casefold(), vendor.sha)
                    self.rules.setdefault(pin, {}).setdefault(rule.path, rule)

    def mapped_seeds(self, vendor: Vendor) -> tuple["ExcludedItem", ...]:
        """Offer pin-wide hazards and known callers to a partial mapping.

        Args:
            vendor: Import whose mapping may omit some affected paths.

        Returns:
            Inherited seeds to intersect with this mapping's actual payload.
        """
        from ai_skills_engine.inventory.excluded_item import ExcludedItem

        pin = (vendor.repo.casefold(), vendor.sha)
        own = {rule.path for rule in vendor.exclude_paths if rule.category}
        rows = {
            ExcludedItem(vendor.id, path, path, rule.reason, "security", rule.cause)
            for path, rule in self.rules.get(pin, {}).items()
            if path not in own
        }
        origin = origin_locator(pin[0])
        rows.update(
            replace(row, vendor=vendor.id, identities=())
            for (source, rev, _), row in self.blocked.items()
            if source == origin and rev == vendor.sha and row.path not in own
        )
        return tuple(sorted(rows))

    def secure_import(self, vendor: Vendor, *, mapped: bool) -> Vendor:
        """Apply shared security rules to the same pin on every import route.

        Args:
            vendor: Nested import with its own mapping and selectors.
            mapped: Intersect inherited seeds with a partial mapping separately.

        Returns:
            The nested import with inherited security exclusions.

        Raises:
            ValueError: If the nested import changes a protected revision.
        """
        repo = vendor.repo.casefold()
        for source, revision in self.rules:
            if source == repo and revision != vendor.sha:
                raise ValueError(
                    f"Vendor policy forbids importing {vendor.repo} as {vendor.id}"
                )
        rules = self.rules.get((repo, vendor.sha))
        if mapped or not rules:
            return vendor
        local = [rule.path for rule in vendor.exclude_paths]
        if len(set(local)) != len(local):
            # Leave duplicates intact for apply_exclusions to diagnose.
            return vendor
        inherited = rules.keys() - {
            rule.path for rule in vendor.exclude_paths if rule.category == "security"
        }
        if not inherited:
            return vendor
        # Keep selectors and preferences local. A security rule wins over a
        # preference for the same path, even if another route supplied it.
        return replace(
            vendor,
            exclude=(
                *(
                    item
                    for item in vendor.exclude or ()
                    if isinstance(item, str) or item.path not in inherited
                ),
                *(rules[path] for path in sorted(inherited)),
            ),
        )


@dataclass(frozen=True)
class Context:
    """Pinned publication identity and visited repository/revision pairs."""

    origin: str
    rev: str | None
    policy: Policy | None
    ancestors: tuple[tuple[str, str | None], ...] = ()
    attestations: tuple[Authorship, ...] = ()
    migrations: tuple[tuple[str, str], ...] = ()
    security: ImportSecurity = field(default_factory=ImportSecurity)
    importer: Manifest | None = None


def origin_locator(value: str) -> str:
    """Normalize shorthand GitHub repos without changing qualified locators.

    Args:
        value: Publisher repository or vendor locator.

    Returns:
        Locator suitable for exact consumer deny matching.
    """
    return (
        "github.com/" + value if value.count("/") == 1 and ":" not in value else value
    )
