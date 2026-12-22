"""Managed skill projections with hash guards and one durable rollback generation."""

import base64
import hashlib
import json
import os
from dataclasses import dataclass, replace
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
from ai_skills_engine.install.inventory import merge_indexes
from ai_skills_engine.install.legacy import select_packages
from ai_skills_engine.install.payload import role_documents, skills
from ai_skills_engine.install.plan import Plan, Request
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import (
    Profile,
    dump_profile,
    load_profile,
    profile_lock,
)
from ai_skills_engine.install.projection import (
    host_prefixes,
    managed_prefixes,
    omissions,
    project_specialist,
    role_directory,
)
from ai_skills_engine.install.strict_json import load_object
from ai_skills_engine.install.verify import VerifiedPackage
from ai_skills_engine.parity.runtime import require_parity


@dataclass(frozen=True)
class _Image:
    """One regular file, including its permissions even on a mode-only change."""

    data: bytes
    mode: int = 0o644


type Changes = dict[str, tuple[_Image | None, _Image | None]]
type Receipts = dict[str, dict[str, Any]]


def _path(profile: Path, name: str) -> Path:
    """Confine journal entries to host directories and the profile."""
    if name == "@profile":
        return profile
    if not any(name.startswith(prefix + "/") for prefix in managed_prefixes()):
        raise InstallError(f"invalid managed path: {name}")
    return unlinked(Path.home(), name)


def _read(path: Path) -> _Image | None:
    """Distinguish a missing path from an existing empty file."""
    try:
        with path.open("rb") as stream:
            mode = os.fstat(stream.fileno()).st_mode & 0o777
            return _Image(stream.read(), 0o644 if os.name == "nt" else mode)
    except FileNotFoundError:
        return None


def _hash(data: bytes | None) -> str | None:
    """Hash a file image or record absence."""
    return None if data is None else "sha256:" + hashlib.sha256(data).hexdigest()


def _write(path: Path, data: _Image | None) -> None:
    """Apply one already-guarded operation."""
    if data is None:
        path.unlink(missing_ok=True)
    else:
        atomic_write(path=path, data=data.data, mode=data.mode)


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
            or set(record)
            not in (
                {"before", "after"},
                {"before", "after", "beforeMode", "afterMode"},
            )
            or any(
                type(mode) is not int or not 0 <= mode <= 0o777
                for mode in (
                    record.get("beforeMode", 0o644),
                    record.get("afterMode", 0o644),
                )
            )
            or not isinstance(record["before"], str | None)
        ):
            raise InstallError("invalid rollback journal")
        path = _path(profile, name)
        before = (
            None
            if record["before"] is None
            else _Image(
                base64.b64decode(record["before"], validate=True),
                record.get("beforeMode", 0o644),
            )
        )
        actual = _read(path)
        if partial and actual == before:
            continue
        if _hash(actual.data if actual else None) != record["after"] or (
            actual and actual.mode != record.get("afterMode", 0o644)
        ):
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
    previous = _read(path)
    changes["@profile"] = (
        previous,
        _Image(dump_profile(profile), previous.mode if previous else 0o644),
    )
    records = {
        name: {
            "before": base64.b64encode(before.data).decode() if before else None,
            "beforeMode": before.mode if before else 0o644,
            "after": _hash(after.data if after else None),
            "afterMode": after.mode if after else 0o644,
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
        for name, (before, after) in changes.items():
            target = _path(path, name)
            if _read(target) != before:
                raise InstallError(f"destination changed during install: {target}")
            if before != after:
                _write(target, after)
        pending.replace(path.with_suffix(".rollback"))
    except BaseException:
        _restore(path, pending, partial=True)
        raise


def _claims(receipts: Receipts) -> dict[str, tuple[str, int | None]]:
    """Coalesce identical claims, including owners outside a targeted operation."""
    claims: dict[str, tuple[str, int | None]] = {}
    for record in receipts.values():
        for name, digest in record.get("paths", {}).items():
            # Gateway records only tracked bytes. Older managed writes were 0644.
            mode = (
                record.get("pathModes", {}).get(name, 0o644)
                if "transport" in record
                else None
            )
            if name in claims and claims[name] != (digest, mode):
                raise InstallError(f"destination collision: {name}")
            claims[name] = digest, mode
    return claims


def _changes(
    path: Path,
    previous: Receipts,
    following: Receipts,
    touched: set[str],
    payloads: dict[str, _Image],
    links: Links,
) -> Changes:
    """Validate old ownership and plan one write per path after all claims settle."""
    old = _claims(previous)
    new = _claims(following)
    changes: Changes = {}
    for name in sorted(touched):
        # A checked legacy link is detached once, before writing any child.
        detached = any(name.startswith(link + "/") for link in links)
        before = None if detached else _read(_path(path, name))
        if name in old:
            digest, mode = old[name]
            if (
                before is None
                or _hash(before.data) != digest
                or (os.name != "nt" and mode is not None and before.mode != mode)
            ):
                raise InstallError(f"edited or missing destination: {name}")
        elif before is not None:
            raise InstallError(
                f"unowned destination: move {Path.home() / name} aside first"
            )
        # An untouched co-owner keeps its file when a selected package drops it.
        after = payloads.get(name, before) if name in new else None
        if after and os.name == "nt":
            # Windows has no POSIX execute bit. Keep canonical modes in receipts.
            after = _Image(after.data)
        changes[name] = before, after
    return changes


def _specialists(request: Request, result: Plan) -> dict[str, dict[str, bytes | str]]:
    """Project the kept specialists each artifact carries: bytes or a refusal.

    Every artifact embeds the specialists its closure requires, so one
    specialist may appear in several artifacts. Each keeps its own copy so
    each containing package claims the file on its own hosts.

    Args:
        request: Verified selection request.
        result: Completed subtraction and verification.

    Returns:
        Artifact package ID to capability ID to the projected bytes or the
        refusal reason.
    """
    kept = frozenset(result.result.capabilities)
    return {
        package.id: {
            key: project_specialist(text=text, name=key.rsplit("/", 1)[1], record=item)
            for key, item, text in role_documents(
                request.artifacts, package, kept, role="specialist"
            )
        }
        for package in result.packages
    }


def _carried(package: VerifiedPackage, kept: frozenset[str]) -> set[str]:
    """List the kept capabilities one artifact delivers, dependencies included.

    Args:
        package: Verified root and embedded index.
        kept: Filtered capability IDs.

    Returns:
        Kept capability IDs in the artifact.
    """
    return {
        item["id"]
        for record in package.index["packages"]
        for item in record["capabilities"]
        if item["id"] in kept
    }


def _project(
    request: Request,
    result: Plan,
    profile: Profile,
    policy: Policy,
    source: str,
    gateway: Gateway,
    *,
    default: bool,
) -> tuple[Profile, Changes, Links, dict[str, dict[str, str]]]:
    """Build the complete operation set without mutating destinations.

    A kept capability a host cannot receive is omitted on that host with
    everything that requires it, and reported, instead of failing the run.
    """
    inventory = merge_indexes(item.index for item in result.packages)
    kept = frozenset(result.result.capabilities)
    specialists = _specialists(request, result)
    refused = {
        key: item
        for projected in specialists.values()
        for key, item in projected.items()
        if isinstance(item, str)
    }
    receipts = dict(result.profile.receipts)
    modes = dict(profile.modes)
    previous = dict(profile.receipts)
    payloads: dict[str, _Image] = {}
    touched: set[str] = set()
    legacy, links = ownership(gateway, {item.id for item in result.packages})
    targets: list[tuple[VerifiedPackage, list[str]]] = []
    # Each host omits only from what the artifacts targeting it deliver.
    delivered: dict[str, set[str]] = {}
    for package in result.packages:
        old = previous.get(package.id, {})
        if package.id in legacy:
            old = {**old, **legacy[package.id]}
            previous[package.id] = old
        touched.update(old.get("paths", {}))
        hosts = sorted(set(request.agents) | set(old.get("hosts", [])))
        if not hosts or not set(hosts) <= DIRECTORIES.keys():
            raise InstallError("select a supported agent with -a")
        for host in hosts:
            policy.require_modes(host, {"user-explode"})
            modes[host] = "user-explode"
        if old.get("attestation") == "verified" and package.attestation != "verified":
            raise InstallError("refusing to downgrade an attested install")
        carried = _carried(package, kept)
        for host in hosts:
            delivered.setdefault(host, set()).update(carried)
        targets.append((package, hosts))
    if policy.strict:
        for host, ids in sorted(delivered.items()):
            require_parity(
                host=host,
                mode="user-explode",
                scope="user",
                roles={inventory.capabilities[key]["role"] for key in ids},
            )
    omitted = {
        host: omissions(inventory=inventory, kept=ids, host=host, refused=refused)
        for host, ids in sorted(delivered.items())
    }
    for package, hosts in targets:
        files: dict[str, str] = {}
        path_modes: dict[str, int] = {}
        entries = [
            (key, "skill", name, data, mode)
            for key, name, data, mode in skills(request.artifacts, package, kept)
        ]
        # A specialist several artifacts carry is claimed by each of them on
        # its own hosts; identical bytes coalesce and differing bytes collide.
        entries += [
            (key, "specialist", key.rsplit("/", 1)[1] + ".md", data, 0o644)
            for key, data in sorted(specialists[package.id].items())
            if isinstance(data, bytes)
        ]
        for key, role, name, data, mode in entries:
            image = _Image(data, mode)
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            for host in hosts:
                directory = role_directory(role=role, host=host)
                if key in omitted[host] or directory is None:
                    continue
                relative = directory + "/" + name
                if payloads.setdefault(relative, image) != image:
                    raise InstallError(f"destination collision: {relative}")
                files[relative] = digest
                path_modes[relative] = mode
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
            "pathModes": path_modes,
            "defaultSource": default,
            "policyFingerprint": _hash(
                json.dumps(policy.sources, sort_keys=True).encode()
            ),
        }
    for name, hashes in links.items():
        check_store(name, hashes)
    touched.update(payloads)
    changes = _changes(
        request.profile_path, previous, receipts, touched, payloads, links
    )
    following = replace(
        result.profile,
        receipts=receipts,
        modes=modes,
        gateway_imports=profile.gateway_imports.union(legacy),
    )
    return (
        following,
        changes,
        links,
        {key: item for key, item in omitted.items() if item},
    )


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
    following, changes, links, omitted = _project(
        request, result, profile, policy, source, gateway, default=default
    )
    if not dry_run:
        with profile_lock(request.profile_path):
            if profile != load_profile(request.profile_path):
                raise InstallError("profile changed during install, retry")
            if gateway != pending_imports(profile):
                raise InstallError("gateway ownership changed during install, retry")
            _commit(request.profile_path, following, changes, links)
    return replace(
        result, profile=following, changed=following != profile, omitted=omitted
    )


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
    touched: set[str] = set()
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
            if not any(
                name.startswith(prefix + "/")
                for host in selected
                for prefix in host_prefixes(host)
            ):
                retained[name] = expected
                continue
            touched.add(name)
        if remaining:
            receipts[key] = {**record, "hosts": remaining, "paths": retained}
            if "pathModes" in record:
                receipts[key]["pathModes"] = {
                    name: record["pathModes"][name] for name in retained
                }
        else:
            del receipts[key], artifacts[key]
    if not removed:
        raise InstallError("no matching managed user installation")
    changes = _changes(path, dict(profile.receipts), receipts, touched, {}, {})
    if not dry_run:
        with profile_lock(path):
            if profile != load_profile(path):
                raise InstallError("profile changed during remove, retry")
            _commit(
                path, replace(profile, receipts=receipts, artifacts=artifacts), changes
            )
    return removed
