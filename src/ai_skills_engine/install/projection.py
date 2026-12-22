"""Where managed user delivery projects each role, and what each host omits.

Specialists use verified host directories. Executable trees occupy private
directories. Only granted registrations enter shared host configuration.

On a host without a target for a role, a kept capability of that role is
omitted on that host and reported, together with every kept capability whose
closure requires it, instead of failing the whole transaction.
"""

import json
import re
from collections.abc import Iterable, Mapping
from typing import Any

import yaml

from ai_skills_engine.frontmatter import split_frontmatter
from ai_skills_engine.install.executable import TARGETS
from ai_skills_engine.install.gateway import DIRECTORIES
from ai_skills_engine.install.inventory import Inventory
from ai_skills_engine.manifest.policy import requirement_reason
from ai_skills_engine.trust.frontmatter import parse_frontmatter

# Role -> host -> home-relative directory, for supported user-explode cells.
ROLE_DIRECTORIES: Mapping[str, Mapping[str, str]] = {
    "specialist": {"cursor": ".cursor/agents"},
    **{
        role: {
            host: f".ai-skills/executables/{host}/{role}"
            for host, targets in TARGETS.items()
            if role in targets
        }
        for role in ("integration", "lifecycle")
    },
}
# Frontmatter keys that restrict a specialist; cursor-agent carries none.
_RESTRICTIONS = ("tools", "disallowedTools", "permissionMode")
# Plain YAML scalars that need no quoting (same rule as the npm projection).
_PLAIN = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ,.()'/_+-]*")
# YAML 1.2 core numbers that YAML 1.1 reads as strings.
_YAML12_NUMBER = re.compile(
    r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
    r"|0o[0-7]+|0x[0-9a-fA-F]+|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)"
)


def role_directory(*, role: str, host: str) -> str | None:
    """Return where managed delivery writes a role on a host.

    Args:
        role: Capability role.
        host: Managed host ID.

    Returns:
        Home-relative directory, or None when the host has no target.
    """
    if role == "skill":
        return DIRECTORIES.get(host)
    return ROLE_DIRECTORIES.get(role, {}).get(host)


def host_prefixes(host: str) -> tuple[str, ...]:
    """List every managed directory a host's receipts may name.

    Args:
        host: Managed host ID.

    Returns:
        Skill directory first, then role directories.
    """
    return (
        DIRECTORIES[host],
        *(
            hosts[host]
            for _, hosts in sorted(ROLE_DIRECTORIES.items())
            if host in hosts
        ),
    )


def managed_prefixes() -> tuple[str, ...]:
    """List every directory managed delivery may write on any host.

    Returns:
        Sorted, de-duplicated home-relative directories.
    """
    return tuple(sorted({item for host in DIRECTORIES for item in host_prefixes(host)}))


def _unsupported(*, role: str, host: str) -> str:
    """Explain a missing role target.

    Args:
        role: Capability role.
        host: Managed host ID.

    Returns:
        Reason text.
    """
    return (
        f"unsupported projection: {role} on {host} "
        f"(managed user delivery has no {role} target for {host})"
    )


def omissions(
    *,
    inventory: Inventory,
    kept: Iterable[str],
    host: str,
    refused: Mapping[str, str],
) -> dict[str, str]:
    """Decide which kept capabilities a host cannot receive, and why.

    Args:
        inventory: Merged inventory of the delivered packages.
        kept: Capabilities the filter kept.
        host: Managed host ID.
        refused: Supported-role capabilities whose bytes cannot be projected,
            with the reason.

    Returns:
        Omitted capability IDs mapped to reasons: unprojectable capabilities
        first, then every kept capability whose closure requires one.
    """
    kept = sorted(kept)
    direct: dict[str, str] = {}
    for key in kept:
        role = inventory.capabilities[key]["role"]
        if key in refused:
            direct[key] = refused[key]
        elif role_directory(role=role, host=host) is None:
            direct[key] = _unsupported(role=role, host=host)
    omitted = dict(direct)
    for key in kept:
        if key in omitted:
            continue
        needed = {
            target: direct[target]
            for target in inventory.closure(key)[0]
            if target in direct
        }
        if needed:
            omitted[key] = requirement_reason(blocked=needed)
    return dict(sorted(omitted.items()))


def _scalar(value: str) -> str:
    """Write one frontmatter string so every YAML reader reads it back.

    Args:
        value: String value.

    Returns:
        Plain scalar when unambiguous, else a JSON (YAML flow) string.
    """
    if (
        _PLAIN.fullmatch(value)
        and not _YAML12_NUMBER.fullmatch(value)
        and yaml.safe_load(f"value: {value}") == {"value": value}
    ):
        return value
    return json.dumps(value)


def project_specialist(
    *, text: str, name: str, record: Mapping[str, Any]
) -> bytes | str:
    """Convert a ``claude-code-agent`` specialist to a ``cursor-agent`` file.

    Args:
        text: Delivered agent document.
        name: Destination name, used when the source names none.
        record: Index record the filter evaluated.

    Returns:
        The projected bytes, or why the specialist cannot be projected.
    """
    if record.get("dialect") != "claude-code-agent":
        return f"unsupported projection: specialist dialect {record.get('dialect')}"
    # ``execSurface`` is the digest-bound frontmatter surface the builder adds
    # to a gated document (artifact.py ``executable``). ``executionSurface`` is
    # the delivered JSON every record carries, ``{}`` for documents. Refuse both.
    if "execSurface" in record or record.get("executionSurface"):
        return (
            "unsupported projection: cursor-agent cannot carry the "
            "specialist's execution surface"
        )
    try:
        data = parse_frontmatter(text=text, required=True) or {}
    except ValueError as error:
        return f"unsupported projection: {error}"
    lost = [key for key in _RESTRICTIONS if data.get(key) is not None]
    if lost:
        return (
            "unsupported projection: cursor-agent cannot carry tool "
            f"restrictions ({', '.join(lost)})"
        )
    description = data.get("description")
    source_name = data.get("name", "")
    if not isinstance(description, str) or not description.strip():
        return "unsupported projection: a specialist needs a description"
    if not isinstance(source_name, str):
        return "unsupported projection: name must be a string"
    _, body = split_frontmatter(text)
    lines = [
        f"name: {_scalar(source_name or name)}",
        f"description: {_scalar(description.strip())}",
    ]
    body = body.removeprefix("\n")
    return ("---\n" + "\n".join(lines) + "\n---\n" + body).encode("utf-8")
