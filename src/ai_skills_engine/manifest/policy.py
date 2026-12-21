"""Consumer policy, never inherited from vendor declarations."""

from collections.abc import Iterable, Mapping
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


def role_block_reason(*, role: str, rules: Iterable[tuple[str, Iterable[str]]]) -> str:
    """Explain which consumer ``policy.roles`` rules exclude a role.

    Selection and install both use this wording, so a blocked capability
    always names its role, each policy source whose rule excludes it and what
    that rule allows.

    Args:
        role: Blocked role.
        rules: Each excluding policy source with the roles its rule allows.

    Returns:
        Reason text, for example ``role specialist excluded by consumer
        policy.roles in ai-skills.yaml (allows: skill)``.
    """
    clauses = [
        f"policy.roles in {source} "
        f"(allows: {', '.join(sorted(map(str, allowed))) or 'no roles'})"
        for source, allowed in rules
    ]
    return f"role {role} excluded by consumer " + "; ".join(clauses or ["policy.roles"])


def requirement_reason(*, blocked: Mapping[str, str]) -> str:
    """Explain why a capability is left out: what it requires and why not.

    Selection and install both use this wording for a capability that arrives
    by default but requires a role the consumer's policy blocks.

    Args:
        blocked: Each blocked required ID with its ``role_block_reason``.

    Returns:
        Reason text naming every blocked requirement and each blocking rule.
    """
    targets = ", ".join(sorted(blocked))
    reasons = "; ".join(sorted(set(blocked.values())))
    return f"requires {targets}; {reasons}"
