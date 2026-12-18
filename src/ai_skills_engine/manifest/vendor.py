"""Pinned vendor import declaration."""

from collections.abc import Mapping
from dataclasses import dataclass

from ai_skills_engine.manifest.mapping import VendorMapping
from ai_skills_engine.manifest.record import Record
from ai_skills_engine.registry.ingest_allow import IngestAllow
from ai_skills_engine.registry.ingest_limits import IngestLimits
from ai_skills_engine.registry.path_exclusion import PathExclusion


@dataclass(frozen=True)
class Vendor(Record):
    """Import metadata and consumer-owned selection; no vendor trust grants."""

    id: str
    repo: str
    sha: str
    display_ref: str | None = None
    branch: str | None = None
    license: str | None = None
    homepage: str | None = None
    moved_from: tuple[str, ...] | None = None
    retired: Mapping[str, str] | None = None
    mapping: VendorMapping | None = None
    include: tuple[str, ...] | None = None
    exclude: tuple[str | PathExclusion, ...] | None = None
    ingest_allow: tuple[IngestAllow, ...] = ()
    ingest_limits: IngestLimits | None = None

    @property
    def exclude_selectors(self) -> tuple[str, ...] | None:
        """Plain-string exclusions: capability and package selectors.

        Returns:
            Selectors in manifest order, or None when ``exclude`` is absent.
        """
        if self.exclude is None:
            return None
        return tuple(item for item in self.exclude if isinstance(item, str))

    @property
    def exclude_paths(self) -> tuple[PathExclusion, ...]:
        """Object exclusions: vendor paths left undelivered, each with a reason.

        Returns:
            Path exclusions in manifest order.
        """
        return tuple(
            item for item in self.exclude or () if isinstance(item, PathExclusion)
        )
