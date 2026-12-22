"""Vendor import filters recorded by the resolution lock."""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class Filters:
    """Manifest ``include``/``exclude`` filters of one vendor import.

    Attributes:
        include: Declared include selectors, in manifest order.
        exclude: Declared exclude selectors (plain strings), in manifest order.
        exclude_paths: Paths of the declared path exclusions, in manifest
            order, kept apart from selectors so the two never read alike.
            Exclusion reasons are not recorded, so editing a reason leaves the
            lock unchanged.
    """

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    exclude_paths: tuple[str, ...] = ()

    @classmethod
    def from_entry(cls, entry: Mapping[str, Any]) -> "Filters":
        """Extract lock filters from the final manifest after any selector rewrites."""
        excludes = tuple(entry.get("exclude", ()))
        return cls(
            include=tuple(entry.get("include", ())),
            exclude=tuple(item for item in excludes if not isinstance(item, dict)),
            # A path exclusion locks its path, apart from selectors; its
            # reason never reaches the lock.
            exclude_paths=tuple(
                item["path"]
                for item in excludes
                if isinstance(item, dict) and isinstance(item.get("path"), str)
            ),
        )

    def to_json(self) -> dict[str, Any]:
        """Encode the record with its lock field names.

        ``excludePaths`` is written only when a path exclusion exists, so
        locks without one keep their bytes.

        Returns:
            JSON-compatible mapping.
        """
        encoded: dict[str, Any] = {
            "include": list(self.include),
            "exclude": list(self.exclude),
        }
        if self.exclude_paths:
            encoded["excludePaths"] = list(self.exclude_paths)
        return encoded
