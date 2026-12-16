"""Install-plane checks over schema-validated metadata and consumer grants."""

from collections.abc import Iterator, Mapping
from typing import Any

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.policy import Document, Policy
from ai_skills_engine.trust.surface import FIELDS, launchers


def grants(policy: Policy) -> Iterator[tuple[str, Document]]:
    """Yield each complete grant independently, retaining its source.

    Args:
        policy: Effective consumer inputs.

    Yields:
        Path and one approval. Partial approvals never combine.
    """
    for path, document in policy.sources:
        trust = document.get("trust")
        if isinstance(trust, dict):
            for grant in trust.get("grants", []):
                yield path, grant


def proposal(record: Mapping[str, Any]) -> Document:
    """Bind the normalized surface to the delivered tree and its original author.

    Args:
        record: Executable from a schema-checked v1 artifact index.

    Returns:
        Ready-to-paste grant.

    Raises:
        InstallError: For missing or inconsistent metadata.
    """
    surface = record.get("execSurface")
    if (
        not surface
        or f":{record['role']}/" not in record["id"]
        or not record.get("origin")
        or not record.get("treeDigest")
        or record["origin"] != record["lineage"][0]["lineage"][0]["origin"]
        or surface["launchers"] != launchers(surface["commands"])
        or not (surface["commands"] or surface["endpoints"])
        or (record["role"] == "lifecycle" and not surface["events"])
    ):
        raise InstallError(f"policy-blocked: {record['id']} invalid execution surface")
    return {
        "capability": record["id"],
        "origin": record["origin"],
        "digest": record["treeDigest"],
        **{key: surface[key] for key in FIELDS},
    }


def _delta(current: Document, previous: Document) -> Document:
    """Compare whole argv vectors and other entries by exact equality.

    Args:
        current: Proposed approval.
        previous: One prior grant.

    Returns:
        Newly requested entries.
    """
    return {
        key: [item for item in current[key] if item not in previous.get(key, [])]
        for key in FIELDS
    }


def evaluate(record: Mapping[str, Any], policy: Policy) -> tuple[str | None, Document]:
    """Require one complete matching grant after role and origin policy checks.

    Args:
        record: Executable capability metadata.
        policy: All consumer restrictions.

    Returns:
        Refusal code or None, and additions relative to the closest grant.
    """
    current = proposal(record)
    for _, document in policy.sources:
        trust = document.get("trust", {})
        if trust == "forbid":
            return "trust-forbidden", {}
        if trust.get("forbidUnpinnedLaunchers") and any(
            not item["pinned"] for item in record["execSurface"]["launchers"]
        ):
            return "unpinned-launcher", {}
    candidates = [grant for _, grant in grants(policy)]
    for key, reason in (
        ("capability", "trust-missing"),
        ("origin", "trust-origin-changed"),
        ("digest", "trust-digest-changed"),
    ):
        matches = [item for item in candidates if item[key] == current[key]]
        if not matches:
            previous = candidates[0] if candidates and key != "capability" else {}
            return reason, _delta(current=current, previous=previous)
        candidates = matches
    deltas = [_delta(current=current, previous=item) for item in candidates]
    delta = min(deltas, key=lambda item: sum(map(len, item.values())))
    return ("trust-new-surface" if any(delta.values()) else None), delta
