"""Consumer-only restrictions evaluated before the artifact is opened."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.selectors import DenyRule
from ai_skills_engine.manifest.policy_schema import policy_schema, policy_validator
from ai_skills_engine.registry.registry import load_unique_yaml_text

type Document = dict[str, Any]


def validate_policy(value: object, *, source: str, repo: bool = False) -> Document:
    """Validate a policy without accepting authority from artifact metadata.

    Args:
        value: Parsed YAML.
        source: Source path for diagnostics.
        repo: Whether to allow manifest-only fields.

    Returns:
        Valid policy document.

    Raises:
        InstallError: For an unknown version, key or malformed value.
    """
    try:
        error = next(policy_validator(repo=repo).iter_errors(value), None)
    except (TypeError, RecursionError) as exc:
        raise InstallError(f"{source}: invalid policy: {exc}") from exc
    if error or not isinstance(value, dict):
        detail = f"{error.json_path}: {error.message}" if error else "expected mapping"
        raise InstallError(f"{source}: invalid policy {detail}")
    return value


def _read(path: Path, *, required: bool = False, repo: bool = False) -> Document | None:
    """Read a consumer file, distinguishing missing defaults from broken links."""
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            if not required:
                return None
            raise
        data = load_unique_yaml_text(
            text=path.read_text(encoding="utf-8"), source=str(path)
        )
    except (OSError, ValueError, TypeError, RecursionError) as exc:
        raise InstallError(f"{path}: cannot read policy: {exc}") from exc
    if repo:
        if not isinstance(data, dict):
            raise InstallError(f"{path}: expected a manifest mapping")
        if "apiVersion" in data and data["apiVersion"] != "ai-skills.dev/v1":
            raise InstallError(f"{path}: unknown manifest apiVersion")
        if "policy" not in data:
            return None
        data = data["policy"]
    return validate_policy(data, source=str(path), repo=repo)


@dataclass(frozen=True)
class Policy:
    """Every allow constraint must match, even for overlapping origin prefixes."""

    sources: tuple[tuple[str, Document], ...] = ()

    tag: str | None = None

    @property
    def denies(self) -> tuple[DenyRule, ...]:
        """Union repository and organization vetoes with their source paths."""
        return tuple(
            DenyRule(origin=origin, source=source)
            for source, doc in self.sources
            for origin in (
                *doc.get("vendors", {}).get("deny", []),
                *doc.get("deny", {}).get("origins", []),
            )
        )

    @property
    def allows(self) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """Retain each allow-list for intersection at every lineage hop."""
        return tuple(
            (source, tuple(doc["vendors"]["allow"]))
            for source, doc in self.sources
            if "allow" in doc.get("vendors", {})
        )

    @property
    def roles(self) -> frozenset[str] | None:
        """Intersect explicit role lists, preserving an explicit empty list."""
        result = None
        for _, doc in self.sources:
            if "roles" in doc:
                roles = doc["roles"]
                allowed = frozenset(
                    roles if isinstance(roles, list) else roles["allow"]
                )
                result = allowed if result is None else result & allowed
        return result

    def role_rules(self, role: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """Return each source whose roles rule excludes ``role``.

        Args:
            role: Capability role to check.

        Returns:
            Source path and the roles its rule allows, in load order.
        """
        rules = []
        for source, doc in self.sources:
            if "roles" in doc:
                value = doc["roles"]
                allowed = tuple(value if isinstance(value, list) else value["allow"])
                if role not in allowed:
                    rules.append((source, allowed))
        return tuple(rules)

    @property
    def strict(self) -> bool:
        """Combine provenance requirements. Artifact v1 always requires lineage."""
        return any(
            doc.get("provenance", {}).get("strict", False) for _, doc in self.sources
        )

    @property
    def attestation_required(self) -> bool:
        """Any source can require a signed bundle."""
        return any(
            doc.get("attestation", {}).get("required", False) for _, doc in self.sources
        )

    @property
    def attestation_rules(self) -> list[Document]:
        """Every source's signer and root constraints must independently pass."""
        return [
            {key: rule[key] for key in ("identities", "trustedRoot") if key in rule}
            for _, doc in self.sources
            if (rule := doc.get("attestation"))
            and ("identities" in rule or "trustedRoot" in rule)
        ]

    @property
    def network(self) -> str:
        """Return the narrowest network permission from all consumer sources."""
        levels = ("none", "artifact-only", "any")
        return levels[
            min(
                (levels.index(doc.get("network", "any")) for _, doc in self.sources),
                default=2,
            )
        ]

    def require_transport(self, transport: str, *, local: bool = False) -> None:
        """Require a classified transport allowed by every policy source.

        Args:
            local: Whether the bytes are already installed locally.
            transport: Transport established by the reader, never artifact data.

        Raises:
            InstallError: On an unknown or forbidden transport.
        """
        kinds = policy_schema()["$defs"]["transports"]["properties"]["allow"]["items"]
        if transport not in kinds["enum"]:
            raise InstallError(f"unclassified artifact transport: {transport}")
        if not local and transport != "file" and self.network == "none":
            raise InstallError(
                f"policy-blocked: network none forbids transport {transport}"
            )
        legacy = {"offline": "file", "git-marketplace": "git"}
        for path, doc in self.sources:
            value = doc.get("transports")
            if value is None:
                continue
            allowed = value if isinstance(value, list) else value["allow"]
            if transport not in {legacy.get(item, item) for item in allowed}:
                raise InstallError(f"policy-blocked: transport {transport} by {path}")

    def require_modes(self, host: str, candidates: set[str]) -> None:
        """Intersect the caller's candidates with all host restrictions.

        Args:
            host: Requested destination.
            candidates: Modes consistent with the requested scope and flags.

        Raises:
            InstallError: If no mode survives.
        """
        remaining = candidates.copy()
        for path, doc in self.sources:
            if host in doc.get("hosts", {}):
                remaining.intersection_update(doc["hosts"][host]["modes"])
            if host in doc.get("modes", {}):
                remaining.intersection_update([doc["modes"][host]])
            if not remaining:
                raise InstallError(f"policy-blocked: {host} delivery denied by {path}")


def load_policy(
    *,
    repo_root: Path,
    profile_path: Path,
    profile: Document | None,
    env: Mapping[str, str],
    system: Path | None = None,
) -> Policy:
    """Load system, explicit, repository and profile policy in order.

    Args:
        repo_root: Consumer repository, never the artifact directory.
        profile_path: Selection profile path.
        profile: Embedded consumer policy.
        env: Injected environment.
        system: System file override for tests.

    Returns:
        Restrictions with their source paths.
    """
    system = system or (
        Path(env.get("ProgramData", r"C:\ProgramData")) / "ai-skills/policy.yaml"
        if os.name == "nt"
        else Path("/etc/ai-skills/policy.yaml")
    )
    inputs = [(system, _read(system))]
    if "AI_SKILLS_POLICY" in env:
        explicit = Path(env["AI_SKILLS_POLICY"])
        inputs.append((explicit, _read(explicit, required=True)))
    repo = repo_root / "ai-skills.yaml"
    inputs.extend([(repo, _read(repo, repo=True)), (profile_path, profile)])
    return Policy(tuple((str(path), doc) for path, doc in inputs if doc is not None))
