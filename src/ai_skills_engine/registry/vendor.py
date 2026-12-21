"""Vendor registry record."""

from __future__ import annotations

from dataclasses import dataclass, field

from ai_skills_engine.manifest.mapping import VendorMapping
from ai_skills_engine.registry.ingest_allow import IngestAllow
from ai_skills_engine.registry.ingest_limits import IngestLimits
from ai_skills_engine.registry.path_exclusion import PathExclusion
from ai_skills_engine.registry.vendor_plugin import VendorPlugin


@dataclass(frozen=True)
class Vendor:
    """One SHA-pinned third-party skill vendor.

    ``display_ref`` is the optional consumer-facing pin (``displayRef``).
    Bake uses it as the plugin version when it is a tag; floating pins
    such as ``latest`` fall back to the short SHA.
    ``branch`` optionally selects the upstream heads ref for automated repins.
    ``moved_from`` lists repositories the vendor was previously sourced from
    (``movedFrom``) so installs saved against them migrate on update.
    ``retired`` pairs a package id removed upstream with the reason shown to
    anyone installing or updating it.
    ``exclude`` lists path exclusions, each with a reason (ADR 0012).
    """

    id: str
    repo: str
    sha: str
    skill_roots: tuple[str, ...]
    license: str
    homepage: str
    display_ref: str | None = None
    plugins: tuple[VendorPlugin, ...] = ()
    branch: str | None = None
    moved_from: tuple[str, ...] = ()
    retired: tuple[tuple[str, str], ...] = ()
    ingest_allow: tuple[IngestAllow, ...] = ()
    ingest_limits: IngestLimits = field(default_factory=IngestLimits)
    exclude: tuple[PathExclusion, ...] = ()
    security_mapping: VendorMapping | None = None
    security: tuple[tuple[str, str], ...] = ()

    @property
    def blocked(self) -> tuple[str, ...]:
        """Source paths excluded for security across all slices."""
        return tuple(sorted({path for _, path in self.security}))

    @property
    def preferences(self) -> tuple[PathExclusion, ...]:
        """Whole-item preference filters."""
        return tuple(rule for rule in self.exclude if not rule.category)
