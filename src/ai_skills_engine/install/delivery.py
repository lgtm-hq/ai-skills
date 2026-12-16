"""Managed skill projections with hash guards and one durable rollback generation."""

import base64
import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.payload import checked_path, skills
from ai_skills_engine.install.plan import Plan, Request
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import (
    Profile,
    dump_profile,
    load_profile,
    profile_lock,
)
from ai_skills_engine.install.strict_json import load_object

DIRECTORIES = {
    "cursor": ".cursor/skills",
    "claude-code": ".claude/skills",
    "codex": ".codex/skills",
    "copilot": ".copilot/skills",
}
type Changes = dict[str, tuple[bytes | None, bytes | None]]


def _path(profile: Path, name: str) -> Path:
    """Confine journal entries to host directories and the profile."""
    if name == "@profile":
        return profile
    checked_path(name)
    if not any(name.startswith(prefix + "/") for prefix in DIRECTORIES.values()):
        raise InstallError(f"invalid managed path: {name}")
    current = Path.home()
    for part in name.split("/"):
        current /= part
        if current.is_symlink() or current.is_junction():
            raise InstallError(f"refusing linked destination: {current}")
    return current


def _read(path: Path) -> bytes | None:
    """Distinguish a missing path from an existing empty file."""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _hash(data: bytes | None) -> str | None:
    """Hash a file image or record absence."""
    return None if data is None else "sha256:" + hashlib.sha256(data).hexdigest()


def _write(path: Path, data: bytes | None) -> None:
    """Apply one already-guarded operation."""
    if data is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write(path=path, data=data)


def _restore(profile: Path, journal: Path, *, partial: bool) -> None:
    """Preflight every postimage before restoring any preimage."""
    records = load_object(journal.read_bytes(), source=str(journal))
    if "@profile" not in records:
        raise InstallError("rollback journal is missing its profile")
    restore = {}
    for name, record in records.items():
        if (
            not isinstance(record, dict)
            or set(record) != {"before", "after"}
            or not isinstance(record["before"], str | None)
        ):
            raise InstallError("invalid rollback journal")
        path = _path(profile, name)
        before = (
            None
            if record["before"] is None
            else base64.b64decode(record["before"], validate=True)
        )
        actual = _read(path)
        if partial and actual == before:
            continue
        if _hash(actual) != record["after"]:
            raise InstallError(f"rollback refused: edited path {path}")
        restore[path] = before
    if not partial:
        journal = journal.rename(profile.with_suffix(".pending"))
    for path, data in restore.items():
        _write(path, data)
    journal.unlink()


def rollback(profile: Path) -> None:
    """Recover an interrupted write or undo the last managed generation.

    Args:
        profile: Profile containing the managed receipts.
    """
    with profile_lock(profile):
        pending = profile.with_suffix(".pending")
        if pending.exists():
            _restore(profile, pending, partial=True)
        else:
            _restore(profile, profile.with_suffix(".rollback"), partial=False)


def _commit(path: Path, profile: Profile, changes: Changes) -> None:
    """Publish the new profile last, preserving preimages across crashes."""
    pending = path.with_suffix(".pending")
    if pending.exists():
        raise InstallError("interrupted transaction: run sk rollback before retrying")
    changes["@profile"] = (_read(path), dump_profile(profile))
    records = {
        name: {
            "before": None if before is None else base64.b64encode(before).decode(),
            "after": _hash(after),
        }
        for name, (before, after) in changes.items()
        if before != after
    }
    if not records:
        return
    if "@profile" not in records:
        raise InstallError("destination changes need a new receipt")
    atomic_write(path=pending, data=json.dumps(records).encode(), mode=0o600)
    try:
        for name in records:
            target = _path(path, name)
            before, after = changes[name]
            if _read(target) != before:
                raise InstallError(f"destination changed during install: {target}")
            _write(target, after)
        pending.replace(path.with_suffix(".rollback"))
    except BaseException:
        _restore(path, pending, partial=True)
        raise


def _project(
    request: Request,
    result: Plan,
    profile: Profile,
    policy: Policy,
    source: str,
    *,
    default: bool,
) -> tuple[Profile, Changes]:
    """Build the complete operation set without mutating destinations."""
    receipts = dict(result.profile.receipts)
    modes = dict(profile.modes)
    changes: Changes = {}
    claimed: set[str] = set()
    for package in result.packages:
        old = profile.receipts.get(package.id, {})
        hosts = sorted(set(request.agents) | set(old.get("hosts", [])))
        if not hosts or not set(hosts) <= DIRECTORIES.keys():
            raise InstallError("select a supported agent with -a")
        for host in hosts:
            policy.require_modes(host, {"user-explode"})
            modes[host] = "user-explode"
        if old.get("attestation") == "verified" and package.attestation != "verified":
            raise InstallError("refusing to downgrade an attested install")
        files: dict[str, Any] = {}
        owned = old.get("paths", {})
        for _, name, data in skills(
            request.artifacts, package, frozenset(result.result.capabilities)
        ):
            for host in hosts:
                relative = DIRECTORIES[host] + "/" + name
                target = _path(request.profile_path, relative)
                if relative in claimed:
                    raise InstallError(f"destination collision: {target}")
                claimed.add(relative)
                before = _read(target)
                if relative not in owned and before is not None:
                    raise InstallError(
                        f"unowned destination: move {target} aside before installing"
                    )
                if _hash(before) != owned.get(relative):
                    raise InstallError(f"edited or unowned destination: {target}")
                files[relative] = _hash(data)
                changes[relative] = before, data
        for relative in owned.keys() - files.keys():
            before = _read(_path(request.profile_path, relative))
            if _hash(before) != owned[relative]:
                raise InstallError(f"edited destination: {relative}")
            changes[relative] = before, None
        transport, _, ref = source.partition(":")
        receipts[package.id] = {
            **receipts[package.id],
            "transport": transport,
            "ref": ref,
            "version": package.index["engineVersion"],
            "hosts": hosts,
            "mode": "user-explode",
            "scope": "user",
            "paths": files,
            "defaultSource": default,
            "policyFingerprint": _hash(
                json.dumps(policy.sources, sort_keys=True).encode()
            ),
        }
    return replace(result.profile, receipts=receipts, modes=modes), changes


def deliver(
    request: Request,
    result: Plan,
    profile: Profile,
    policy: Policy,
    source: str,
    *,
    default: bool,
    dry_run: bool,
) -> Plan:
    """Plan all destinations before locking and committing the generation.

    Args:
        request: Verified selection request.
        result: Completed subtraction and verification.
        profile: Original profile used during planning.
        policy: Effective restrictions.
        source: Canonical transport locator.
        default: Follow the installed launcher version on update.
        dry_run: Suppress all writes.

    Returns:
        Plan including destination receipts.

    Raises:
        InstallError: For an unsupported route or concurrent profile edit.
    """
    if request.scope != "user" or request.mode not in (None, "user-explode"):
        raise InstallError(
            "managed artifact delivery requires --scope user --mode user-explode"
        )
    following, changes = _project(
        request, result, profile, policy, source, default=default
    )
    if not dry_run:
        with profile_lock(request.profile_path):
            if profile != load_profile(request.profile_path):
                raise InstallError("profile changed during install, retry")
            _commit(request.profile_path, following, changes)
    return replace(result, profile=following, changed=following != profile)
