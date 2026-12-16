"""Managed skill projections with hash guards and one durable rollback generation."""

import base64
import hashlib
import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.gateway import (
    DIRECTORIES,
    Gateway,
    Links,
    check_store,
    ownership,
    pending_imports,
    unlinked,
)
from ai_skills_engine.install.legacy import select_packages
from ai_skills_engine.install.payload import skills
from ai_skills_engine.install.plan import Plan, Request
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import (
    Profile,
    dump_profile,
    load_profile,
    profile_lock,
)
from ai_skills_engine.install.strict_json import load_object

type Changes = dict[str, tuple[bytes | None, bytes | None]]


def _path(profile: Path, name: str) -> Path:
    """Confine journal entries to host directories and the profile."""
    if name == "@profile":
        return profile
    if not any(name.startswith(prefix + "/") for prefix in DIRECTORIES.values()):
        raise InstallError(f"invalid managed path: {name}")
    return unlinked(Path.home(), name)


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


def _link_restore(
    records: dict[str, Any], *, partial: bool
) -> tuple[dict[Path, Path], set[Path]]:
    """Allow only directories and files created in place of detached skill links."""
    links = records.pop("@links", {})
    if not isinstance(links, dict):
        raise InstallError("invalid gateway links in rollback journal")
    restore = {}
    directories = set()
    for name, hashes in links.items():
        dest, store = check_store(name, hashes)
        children = [key for key in records if key.startswith(name + "/")]
        if partial and dest.is_symlink() and os.readlink(dest) == str(store):
            # Interrupted before unlink or after this link was already restored.
            for key in children:
                del records[key]
            continue
        if dest.is_symlink() or dest.is_junction():
            raise InstallError(f"rollback refused: changed gateway link {dest}")
        expected = {unlinked(Path.home(), key) for key in children}
        for path in expected:
            for parent in path.parents:
                directories.add(parent)
                if parent == dest:
                    break
        if dest.exists():
            if not dest.is_dir() or dest not in directories:
                raise InstallError(f"rollback refused: unexpected destination {dest}")
            for item in dest.rglob("*"):
                if (
                    item.is_symlink()
                    or item.is_junction()
                    or (item not in (directories if item.is_dir() else expected))
                ):
                    raise InstallError(f"rollback refused: unowned path {item}")
        restore[dest] = store
    return restore, directories


def _restore(profile: Path, journal: Path, *, partial: bool) -> None:
    """Preflight every postimage before restoring any preimage."""
    records = load_object(journal.read_bytes(), source=str(journal))
    if "@profile" not in records:
        raise InstallError("rollback journal is missing its profile")
    links, directories = _link_restore(records, partial=partial)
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
    restore_profile = profile in restore
    previous = restore.pop(profile, None)
    for path, data in restore.items():
        _write(path, data)
    for directory in sorted(
        directories, key=lambda item: len(item.parts), reverse=True
    ):
        if directory.exists():
            directory.rmdir()
    for destination, store in links.items():
        destination.symlink_to(store, target_is_directory=True)
    if restore_profile:
        _write(profile, previous)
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


def _commit(
    path: Path, profile: Profile, changes: Changes, links: Links | None = None
) -> None:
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
    journal = {**records, "@links": links} if links else records
    atomic_write(path=pending, data=json.dumps(journal).encode(), mode=0o600)
    try:
        for name, hashes in (links or {}).items():
            dest, store = check_store(name, hashes)
            if not dest.is_symlink() or os.readlink(dest) != str(store):
                raise InstallError(f"gateway link changed during install: {dest}")
            dest.unlink()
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
    gateway: Gateway,
    *,
    default: bool,
) -> tuple[Profile, Changes, Links]:
    """Build the complete operation set without mutating destinations."""
    receipts = dict(result.profile.receipts)
    modes = dict(profile.modes)
    changes: Changes = {}
    selected = {package.id for package in result.packages}
    claimed = {
        name
        for key, record in profile.receipts.items()
        if key not in selected
        for name in record.get("paths", {})
    }
    imported = set(profile.gateway_imports)
    links: Links = {}
    for package in result.packages:
        old = profile.receipts.get(package.id, {})
        local_links: Links = {}
        if package.id in gateway.plugins:
            old = {**old, **ownership(gateway, package.id, local_links)}
            if links.keys() & local_links.keys():
                raise InstallError("conflicting gateway skill ownership")
            links.update(local_links)
            imported.add(package.id)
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
                if relative in claimed:
                    raise InstallError(f"destination collision: {relative}")
                claimed.add(relative)
                skill = DIRECTORIES[host] + "/" + name.split("/", 1)[0]
                target = Path.home() / relative
                before = (
                    None
                    if skill in local_links
                    else _read(_path(request.profile_path, relative))
                )
                if relative not in owned and before is not None:
                    raise InstallError(
                        f"unowned destination: move {target} aside before installing"
                    )
                if _hash(before) != owned.get(relative):
                    raise InstallError(f"edited or unowned destination: {target}")
                files[relative] = _hash(data)
                changes[relative] = before, data
        for relative in owned.keys() - files.keys():
            if relative in claimed:
                raise InstallError(f"destination collision: {relative}")
            claimed.add(relative)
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
    for name, hashes in links.items():
        check_store(name, hashes)
    following = replace(
        result.profile,
        receipts=receipts,
        modes=modes,
        gateway_imports=frozenset(imported),
    )
    return following, changes, links


def deliver(
    request: Request,
    result: Plan,
    profile: Profile,
    policy: Policy,
    source: str,
    gateway: Gateway,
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
        gateway: Global legacy records eligible for migration.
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
    following, changes, links = _project(
        request, result, profile, policy, source, gateway, default=default
    )
    if not dry_run:
        with profile_lock(request.profile_path):
            if profile != load_profile(request.profile_path):
                raise InstallError("profile changed during install, retry")
            if gateway != pending_imports(profile):
                raise InstallError("gateway ownership changed during install, retry")
            _commit(request.profile_path, following, changes, links)
    return replace(result, profile=following, changed=following != profile)


def remove(
    path: Path,
    *,
    hosts: set[str],
    bundles: list[str],
    vendor: str | None,
    dry_run: bool,
) -> list[tuple[str, str]]:
    """Remove only selected, unchanged projections in one reversible generation.

    Args:
        path: Managed profile.
        hosts: Selected agents, empty for every host of a selected bundle.
        bundles: Qualified or short package names.
        vendor: Optional publisher selector.
        dry_run: Validate without writes.

    Returns:
        Removed package and host pairs.
    """
    profile = load_profile(path)
    receipts = dict(profile.receipts)
    artifacts = dict(profile.artifacts)
    changes: Changes = {}
    removed: list[tuple[str, str]] = []
    packages = select_packages(
        packages=[key for key, item in receipts.items() if "transport" in item],
        skills=bundles,
        bundle=None,
        vendor=vendor,
    )
    for key in packages:
        record = receipts[key]
        selected = set(record["hosts"])
        if hosts:
            selected &= hosts
        if not selected:
            continue
        removed.extend((key, host) for host in sorted(selected))
        remaining = sorted(set(record["hosts"]) - selected)
        retained = {}
        for name, expected in record["paths"].items():
            if not any(name.startswith(DIRECTORIES[host] + "/") for host in selected):
                retained[name] = expected
                continue
            before = _read(_path(path, name))
            if _hash(before) != expected:
                raise InstallError(f"edited or missing destination: {name}")
            changes[name] = before, None
        if remaining:
            receipts[key] = {**record, "hosts": remaining, "paths": retained}
        else:
            del receipts[key], artifacts[key]
    if not removed:
        raise InstallError("no matching managed user installation")
    for record in receipts.values():
        if changes.keys() & record.get("paths", {}).keys():
            raise InstallError("conflicting managed ownership, reconcile receipts")
    if not dry_run:
        with profile_lock(path):
            if profile != load_profile(path):
                raise InstallError("profile changed during remove, retry")
            _commit(
                path, replace(profile, receipts=receipts, artifacts=artifacts), changes
            )
    return removed
