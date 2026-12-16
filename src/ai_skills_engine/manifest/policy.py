"""Consumer policy, never inherited from vendor declarations."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

from ai_skills_engine.manifest.deny import Deny
from ai_skills_engine.manifest.identity import Mode, Role, Transport
from ai_skills_engine.manifest.provenance import Provenance
from ai_skills_engine.manifest.record import Record

type RepoMaterialize = Literal["excluded", "committed"]


@dataclass(frozen=True)
class Policy(Record):
    """Selection, provenance and delivery constraints of this consumer.

    ``repo_materialize`` (``policy.repoMaterialize``) opts the repository
    into committed ``repo-materialize`` output; absent means excluded output.
    """

    trust: str | Mapping[str, object] | None = None
    network: Literal["none", "artifact-only", "any"] | None = None
    attestation: Mapping[str, object] | None = None
    provenance: Provenance | None = None
    deny: Deny | None = None
    roles: tuple[Role, ...] | Mapping[str, tuple[Role, ...]] | None = None
    modes: Mapping[str, Mode] = field(default_factory=dict)
    transports: tuple[Transport, ...] | Mapping[str, tuple[str, ...]] | None = None
    repo_materialize: RepoMaterialize | None = None
    api_version: str | None = None
    hosts: Mapping[str, Mapping[str, tuple[Mode, ...]]] | None = None
    vendors: Mapping[str, tuple[str, ...]] | None = None

    @property
    def allowed_roles(self) -> tuple[Role, ...] | None:
        """Return the allowed roles for either manifest spelling."""
        return self.roles["allow"] if isinstance(self.roles, Mapping) else self.roles
