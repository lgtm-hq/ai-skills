"""Vendor import filters recorded by the resolution lock."""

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
