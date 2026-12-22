"""Compile source cells and evidence without inferring any host support."""

import hashlib
import json
from collections import defaultdict
from datetime import date
from pathlib import Path

from ai_skills_engine.parity.contract import ROUTE, Document, key, validate
from ai_skills_engine.parity.versions import Interval, interval, release
from ai_skills_engine.registry.registry import load_unique_yaml_text
from ai_skills_engine.source_cache import digest_bytes

PARITY = Path("docs/parity")


def adapter_digest(root: Path, host: str) -> str:
    """Bind the host implementation and its shared projection code.

    Args:
        root: Repository root.
        host: Product ID.

    Returns:
        Qualified digest of sorted source names and content digests.

    Raises:
        ValueError: When the host has no source files.
    """
    lib = root / "npm/ai-skills/lib"
    adapters = lib / "adapters"
    files = set((adapters / host).rglob("*.ts"))
    if not files:
        raise ValueError(f"missing adapter source: {host}")
    files.update(adapters.glob("*.ts"))
    for directory in (adapters / "shared", lib / "roles", lib / "modes"):
        files.update(directory.rglob("*.ts"))
    engine = root / "src/ai_skills_engine/install"
    files.update((engine / host).rglob("*.py"))
    files.update(
        engine / name
        for name in ("projection.py", "delivery.py", "gateway.py", "skill_renames.py")
    )
    if host in {"cursor", "claude-code"}:
        files.update(engine.glob("native.py"))
        files.update((engine / "codex").glob("*.py"))
    files.update(engine.glob("config_*.py"))
    files.update(engine.glob("executable.py"))
    files.update(engine.parent.glob("executables.py"))
    sources = {
        p.relative_to(root).as_posix(): digest_bytes(p.read_bytes())
        for p in sorted(files)
    }
    return digest_bytes(json.dumps(sources, sort_keys=True).encode())


def check_raw(directory: Path) -> None:
    """Verify every raw snapshot against its host's complete digest index.

    Args:
        directory: Evidence root.

    Raises:
        ValueError: For a link, malformed index, duplicate or digest mismatch.
    """
    for raw in directory.glob("*/raw"):
        index = raw / "INDEX.sha256"
        actual = {}
        for path in raw.rglob("*"):
            if path.is_symlink() or raw.is_symlink():
                raise ValueError(f"linked raw evidence: {path}")
            if path.is_file() and path != index:
                actual[path.relative_to(raw).as_posix()] = hashlib.sha256(
                    path.read_bytes()
                ).hexdigest()
        expected = {}
        for line in index.read_text(encoding="utf-8").splitlines():
            digest, separator, name = line.partition("  ")
            if not separator or name in expected:
                raise ValueError(f"invalid raw index: {line}")
            expected[name] = digest
        if not expected or actual != expected:
            raise ValueError(f"raw evidence changed, missing or unindexed: {raw}")


def _read(path: Path, name: str) -> Document:
    """Read a schema-checked YAML mapping, rejecting repeated keys."""
    data = load_unique_yaml_text(
        text=path.read_text(encoding="utf-8"), source=str(path)
    )
    if not isinstance(data, dict):
        raise TypeError(f"{path}: expected mapping")
    for field in ("checkedOn", "recheckBy"):
        if type(data.get(field)) is date:
            data[field] = data[field].isoformat()
    validate(data, name)
    return data


def _check_observation(path: Path, record: Document, root: Path) -> None:
    """Follow a derived claim to the exact measured cell and check its cycle."""
    source = record.get("evidence", {})
    kind = source.get("kind")
    if kind == "owner-derived":
        original = path.parent.parent / "none" / path.name
        if original.resolve() != original.absolute():
            raise ValueError(f"{path}: linked derivation")
        measured = _read(original, "record")
        fields = (
            *ROUTE,
            "version",
            "state",
            "observed",
            "lostFields",
            "checkedOn",
            "recheckBy",
        )
        if (
            record["mode"] == "native-plugin"
            or record["steps"]
            or source["derivedFrom"] != [original.relative_to(root).as_posix()]
            or measured.get("policy") != "none"
            or measured.get("evidence", {}).get("kind") not in {"measured", "pending"}
            or any(record[k] != measured[k] for k in fields)
        ):
            raise ValueError(f"{path}: unsupported derivation")
        _check_observation(original, measured, root)
        return
    if kind == "owner-attestation" and (
        record["state"] != "policy-blocked"
        or record["steps"]
        or record["observed"] != "not-measured"
    ):
        raise ValueError(f"{path}: invalid owner attestation")
    if kind in {"pending", "measured"} and not record["steps"]:
        raise ValueError(f"{path}: missing IDE steps")
    if kind == "pending" and record["observed"] != "not-measured":
        raise ValueError(f"{path}: pending evidence cannot claim a measurement")
    if record["state"] == "supported":
        successful = {
            step["phase"]
            for step in record["steps"]
            if step.get("exitCode") == 0 or step.get("outcome") == "observed"
        }
        if not {"install", "reload", "invoke", "remove", "verify"} <= successful:
            raise ValueError(f"{path}: incomplete supported probe")


def _assessment(root: Path, cell: Document) -> Document:
    """Join one cell to its exact source, preserving historical uncertainty."""
    if cell["evidence"] == "docs":
        return {"state": "unverified", "policyMarkers": [], "lostFields": []}
    path = root / PARITY / cell["evidence"]
    if (
        path.resolve() != path.absolute()
        or "raw" in Path(cell["evidence"]).parts
        or Path(cell["evidence"]).parts[1] != cell["host"]
        or path.stem != f"{cell['role']}-{cell['scope']}-{cell['mode']}"
    ):
        raise ValueError(f"invalid evidence path: {path}")
    record = _read(path, "record")
    if record["version"] is not None:
        release(record["version"])
    identity = {field: record[field] for field in ROUTE}
    identity["os"] = record["os"] or "*"
    if (
        any(cell[field] != value for field, value in identity.items())
        or record.get("policy") != cell.get("policy")
        or (record["version"] is None and cell["versions"] != "*")
        or (
            record["version"]
            and not interval(cell["versions"]).overlaps(interval(record["version"]))
        )
    ):
        raise ValueError(f"{key(cell)}: evidence key mismatch")
    state = record["state"]
    if state == "partial" and not record["lostFields"]:
        raise ValueError(f"{key(cell)}: partial requires lostFields")
    if state == "unverified" and "reason:" not in record["notes"].lower():
        raise ValueError(f"{key(cell)}: unverified requires a reason")
    _check_observation(path, record, root)
    return {
        k: record[k]
        for k in (
            "state",
            "version",
            "checkedOn",
            "recheckBy",
            "observed",
            "lostFields",
            "policyMarkers",
        )
    }


def compile_matrix(root: Path) -> Document:
    """Build deterministic install data from a validated source tree.

    Args:
        root: Repository root.

    Returns:
        Matrix with assessments and current adapter digests.

    Raises:
        ValueError: For conflicting cells or invalid evidence.
    """
    root = root.resolve()
    check_raw(root / PARITY / "evidence")
    matrix = _read(root / PARITY / "matrix.yaml", "matrix")
    groups: dict[tuple[str, ...], list[tuple[str, Interval]]] = defaultdict(list)
    cells = []
    for cell in sorted(matrix["cells"], key=key):
        group = (*(cell[k] for k in ROUTE), cell.get("policy", "unassessed"))
        versions = interval(cell["versions"])
        for previous, other in groups[group]:
            if previous == cell["versions"]:
                raise ValueError(f"duplicate cell: {key(cell)}")
            if versions.overlaps(other):
                raise ValueError(f"overlapping versions: {key(cell)} and {previous}")
        groups[group].append((cell["versions"], versions))
        cells.append({"required": False, **cell, **_assessment(root, cell)})
    digests = {
        host: adapter_digest(root, host) for host in sorted({c["host"] for c in cells})
    }
    result = {**matrix, "cells": cells, "adapterDigests": digests}
    validate(result, "compiled")
    return result
