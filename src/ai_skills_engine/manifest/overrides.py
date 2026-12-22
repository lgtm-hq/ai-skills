"""Consumer-owned persisted decisions."""

from collections.abc import Mapping
from dataclasses import dataclass

from ai_skills_engine.manifest.attestation import Attestation
from ai_skills_engine.manifest.collision import Collision
from ai_skills_engine.manifest.migration import Migration
from ai_skills_engine.manifest.projection import ProjectionAcceptance
from ai_skills_engine.manifest.record import Record
from ai_skills_engine.registry.ingest_allow import IngestAllow


@dataclass(frozen=True)
class Overrides(Record):
    """Identity migrations, provenance statements and consumer decisions."""

    migrations: tuple[Migration, ...] = ()
    attestations: tuple[Attestation, ...] = ()
    collisions: tuple[Collision, ...] = ()
    projection: tuple[ProjectionAcceptance, ...] = ()
    config: tuple[Mapping[str, object], ...] = ()
    ingest_allow: tuple[IngestAllow, ...] = ()
