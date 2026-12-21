"""Internal recursion state, always carrying the final consumer's policy."""

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from ai_skills_engine.manifest.policy import Policy
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.provenance.authorship import Authorship

if TYPE_CHECKING:
    from ai_skills_engine.inventory.excluded_item import ExcludedItem


@dataclass(frozen=True)
class Context:
    """Pinned publication identity and visited repository/revision pairs."""

    origin: str
    rev: str | None
    policy: Policy | None
    ancestors: tuple[tuple[str, str | None], ...] = ()
    attestations: tuple[Authorship, ...] = ()
    migrations: tuple[tuple[str, str], ...] = ()
    retired: frozenset[str] = frozenset()
    protected: tuple[Vendor, ...] = ()
    blocked: tuple[tuple[tuple[str, str, str], "ExcludedItem"], ...] = ()

    def secure_import(self, vendor: Vendor) -> Vendor:
        """Apply ancestor security rules to the same pin on every import route.

        Args:
            vendor: Nested import with its own mapping and selectors.

        Returns:
            The nested import with inherited security exclusions.

        Raises:
            ValueError: If the nested import changes a protected revision.
        """
        for source in self.protected:
            if source.repo.casefold() != vendor.repo.casefold():
                continue
            if source.sha != vendor.sha:
                raise ValueError(
                    f"Vendor policy forbids importing {vendor.repo} as {vendor.id}"
                )
            rules = {rule.path: rule for rule in source.exclude_paths if rule.category}
            return replace(
                vendor,
                exclude=(
                    *(
                        item
                        for item in vendor.exclude or ()
                        if isinstance(item, str) or item.path not in rules
                    ),
                    *rules.values(),
                ),
            )
        return vendor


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
