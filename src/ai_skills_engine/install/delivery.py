"""Managed skill projections with hash guards and one durable rollback generation."""

import base64
import hashlib
import json
import os
import stat
import sys
from copy import deepcopy
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.install import native as local
from ai_skills_engine.install.codex import envelope, plugin
from ai_skills_engine.install.codex import host as codex_host
from ai_skills_engine.install.config_keys import Config, decisions
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.executable import (
    FILES,
    TARGETS,
    loss,
    project,
    verified_entries,
)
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
from ai_skills_engine.install.payload import executable_files, role_documents, skills
from ai_skills_engine.install.plan import Command, Plan, Request
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import (
    Profile,
    dump_profile,
    load_profile,
    parse_profile,
    profile_lock,
)
from ai_skills_engine.install.projection import (
    host_prefixes,
    managed_prefixes,
    omissions,
    project_specialist,
    role_directory,
)
from ai_skills_engine.install.skill_renames import Rename, plan_renames, relocate
from ai_skills_engine.install.strict_json import load_object
from ai_skills_engine.install.verify import VerifiedPackage
from ai_skills_engine.parity.runtime import require_parity


@dataclass(frozen=True)
class _Image:
    """One regular file, including its permissions even on a mode-only change."""

    data: bytes
    mode: int = 0o644


# Native routes are managed engine adapters. The gateway only advertises
# their capabilities and cannot authorize a legacy KeptSet.
_NATIVE: dict[str, plugin.Adapter | local.Adapter] = {
    "codex": plugin.Adapter(),
    **{host: local.Adapter(host, "user") for host in local.ROOTS},
}

type Changes = dict[str, tuple[_Image | None, _Image | None]]
type Receipts = dict[str, dict[str, Any]]


def _path(profile: Path, name: str) -> Path:
    """Confine journal entries to host directories and the profile."""
    if name == "@profile":
        return profile
    if name not in FILES and not any(
        name.startswith(prefix + "/")
        for prefix in (*managed_prefixes(), envelope.ROOT, *local.ROOTS.values())
    ):
        raise InstallError(f"invalid managed path: {name}")
    return unlinked(Path.home(), name)


def _read(path: Path) -> _Image | None:
    """Distinguish a missing path from an existing empty file."""
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise InstallError(f"unsafe managed file: {path}")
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


def _restore_configs(profile: Path, records: dict[str, Any], *, partial: bool) -> None:
    """Replay guarded inverses against fresh host bytes, skipping edited keys."""
    for name, record in records.items():
        if name not in FILES:
            raise InstallError("invalid config rollback path")
        path = _path(profile, name)
        actual = _read(path)
        edit = Config(name, actual.data if actual else None, [])
        edit.restore(record, partial=partial)
        for message in edit.drift:
            print(f"rollback skipped edited key: {message}", file=sys.stderr)
        if not edit.undo:
            continue
        data = edit.render()
        if _read(path) != actual:
            raise InstallError(f"config changed during rollback: {path}")
        mode = actual.mode if actual else record["beforeMode"]
        _write(path, _Image(data, mode) if data is not None else None)


def _restore(profile: Path, journal: Path, *, partial: bool) -> None:
    """Preflight every postimage before restoring any preimage."""
    records = load_object(journal.read_bytes(), source=str(journal))
    if "@profile" not in records:
        raise InstallError("rollback journal is missing its profile")
    raw_moves = records.pop("@renames", [])
    if not isinstance(raw_moves, list):
        raise InstallError("invalid skill rename journal")
    try:
        moves = [Rename(**row) for row in raw_moves]
        roots = {move.target: move.locate(partial=partial) for move in moves}
    except (TypeError, AttributeError) as exc:
        raise InstallError("invalid skill rename journal") from exc
    for move in moves:
        if move.target + "/SKILL.md" not in records:
            raise InstallError("missing skill rename journal entry")
        move.check_files(roots[move.target], records)
    links, directories = _link_restore(records, partial=partial)
    configs = records.pop("@configs", {})
    native = records.pop("@native", None)
    preserve = records.pop("@preserveMarketplace", False)
    transition = None
    extra = local.Transition({}, {})
    restore = {}
    for name, record in records.items():
        if (
            name in FILES
            or not isinstance(record, dict)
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
        path = _path(profile, relocate(name, roots))
        before = (
            None
            if record["before"] is None
            else _Image(
                base64.b64decode(record["before"], validate=True),
                record.get("beforeMode", 0o644),
            )
        )
        if name == "@profile" and native is not None:
            if not isinstance(native, str) or _hash(native.encode()) != record["after"]:
                raise InstallError("invalid native rollback journal")
            current = parse_profile(native, source="journal")
            prior = (
                parse_profile(before.data.decode(), source="journal")
                if before
                else Profile()
            )
            transition = plugin.Transition.plan(current, prior)
            extra = local.Transition(current.receipts, prior.receipts)
        actual = _read(path)
        if partial and actual == before:
            continue
        if _hash(actual.data if actual else None) != record["after"] or (
            actual and actual.mode != record.get("afterMode", 0o644)
        ):
            raise InstallError(f"rollback refused: edited path {path}")
        restore[path] = before
    extra.check_journal(records)
    extra.inspect(partial=partial)
    if not transition and any(key.startswith(envelope.ROOT + "/") for key in records):
        raise InstallError("missing native rollback receipt")
    if transition:
        for name, record in records.items():
            if name.startswith(envelope.ROOT + "/"):
                relative = name.removeprefix(envelope.ROOT + "/")
                original = transition.after.files.get(relative)
                installed = transition.before.files.get(relative)
                preimage = record["before"]
                if (
                    (
                        _hash(base64.b64decode(preimage, validate=True))
                        if preimage is not None
                        else None
                    )
                    != (original[0] if original else None)
                    or record["after"] != (installed[0] if installed else None)
                    or (original and original[1] != record.get("beforeMode"))
                    or (installed and installed[1] != record.get("afterMode"))
                ):
                    raise InstallError("native journal does not match receipt")
        if preserve:
            transition = transition.preserve_marketplace()
        transition.inspect(partial=partial)
    if not partial:
        journal = journal.rename(profile.with_suffix(".pending"))
    if transition:
        transition.detach(partial=partial)
    extra.detach(partial=partial)
    _restore_configs(profile, configs, partial=partial)
    restore_profile = profile in restore
    previous = restore.pop(profile, None)
    for path, data in restore.items():
        _write(path, data)
    for move in reversed(moves):
        move.move(reverse=True)
    for directory in sorted(
        directories, key=lambda item: len(item.parts), reverse=True
    ):
        if directory.exists():
            directory.rmdir()
    for destination, store in links.items():
        destination.symlink_to(store, target_is_directory=True)
    if transition:
        transition.attach(recovering=True)
    extra.attach()
    if restore_profile:
        _write(profile, previous)
    journal.unlink()


def check_journal(profile: Path, *, recovering: bool = False) -> None:
    """Reject linked paths and require recovery before planning or committing.

    Args:
        profile: Managed profile path.
        recovering: Allow rollback to consume an interrupted transaction.
    """
    home = Path.home()
    for path in (
        profile,
        profile.with_suffix(".pending"),
        profile.with_suffix(".rollback"),
    ):
        if path.is_relative_to(home):
            unlinked(home, path.relative_to(home).as_posix())
        elif path.is_symlink() or path.is_junction():
            raise InstallError(f"refusing linked profile or journal: {path}")
    if not recovering and profile.with_suffix(".pending").exists():
        raise InstallError("interrupted transaction: run sk rollback before retrying")


def rollback(profile: Path) -> None:
    """Recover an interrupted write or undo the last managed generation.

    Args:
        profile: Profile containing the managed receipts.
    """
    check_journal(profile, recovering=True)
    with profile_lock(profile):
        pending = profile.with_suffix(".pending")
        if pending.exists():
            _restore(profile, pending, partial=True)
        else:
            _restore(profile, profile.with_suffix(".rollback"), partial=False)


def _commit(
    path: Path,
    profile: Profile,
    changes: Changes,
    edits: dict[str, Config],
    links: Links | None = None,
    moves: tuple[Rename, ...] = (),
) -> None:
    """Publish the new profile last, preserving preimages across crashes."""
    pending = path.with_suffix(".pending")
    check_journal(path)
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
        if name not in FILES
        and (before != after or any(name.startswith(m.target + "/") for m in moves))
    }
    if not records and not any(edit.undo for edit in edits.values()):
        return
    if "@profile" not in records:
        raise InstallError("destination changes need a new receipt")
    journal: dict[str, Any] = {**records, "@links": links} if links else records
    configs = {
        name: edit.journal(before.mode if (before := changes[name][0]) else 0o600)
        for name, edit in edits.items()
        if edit.undo
    }
    if configs:
        journal["@configs"] = configs
    if moves:
        journal["@renames"] = [asdict(move) for move in moves]
    old = load_profile(path)
    transition = plugin.Transition.plan(old, profile)
    extra = local.Transition(old.receipts, profile.receipts)
    extra.inspect()
    if transition:
        transition.inspect()
    if transition or extra.before != extra.after:
        journal["@native"] = dump_profile(profile).decode()
    atomic_write(path=pending, data=json.dumps(journal).encode(), mode=0o600)
    try:
        if transition:
            transition.detach()
        extra.detach()
        for name, hashes in (links or {}).items():
            dest, store = check_store(name, hashes)
            if not dest.is_symlink() or os.readlink(dest) != str(store):
                raise InstallError(f"gateway link changed during install: {dest}")
            dest.unlink()
        for move in moves:
            move.check_files(move.source, changes)
            move.move(reverse=False)
        for name, (before, after) in changes.items():
            if name == "@profile":
                if transition:
                    transition.attach()
                extra.attach()
            target = _path(path, name)
            if _read(target) != before:
                raise InstallError(f"destination changed during install: {target}")
            if before != after:
                _write(target, after)
        pending.replace(path.with_suffix(".rollback"))
    except BaseException as failure:
        if isinstance(failure, codex_host.ExistingMarketplace):
            journal["@preserveMarketplace"] = True
            atomic_write(path=pending, data=json.dumps(journal).encode(), mode=0o600)
        try:
            _restore(path, pending, partial=True)
        except (ValueError, OSError) as exc:
            raise InstallError(f"recovery incomplete: {exc}; run sk rollback") from exc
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
    moves: tuple[Rename, ...] = (),
) -> Changes:
    """Validate old ownership and plan one write per path after all claims settle."""
    forward = {move.source: move.target for move in moves}
    reverse = {move.target: move.source for move in moves}
    old = {relocate(name, forward): claim for name, claim in _claims(previous).items()}
    new = _claims(following)
    changes: Changes = {}
    for name in sorted({relocate(item, forward) for item in touched}):
        # A checked legacy link is detached once, before writing any child.
        detached = any(name.startswith(link + "/") for link in links)
        if name in FILES:
            raise InstallError("config files require key ownership")
        before = None if detached else _read(_path(path, relocate(name, reverse)))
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


def _marketplace(
    previous: Receipts,
    receipts: Receipts,
    touched: set[str],
    payloads: dict[str, _Image],
) -> None:
    """Co-own a single deterministic index across targeted updates and removals."""
    data = plugin.manifest(receipts)
    if data or plugin.manifest(previous):
        touched.add(envelope.MARKET)
    if data:
        payloads[envelope.MARKET] = _Image(data)
        for key, record in receipts.items():
            if "codex" in record:
                receipts[key] = {
                    **record,
                    "paths": {**record["paths"], envelope.MARKET: _hash(data)},
                    "pathModes": {**record["pathModes"], envelope.MARKET: 0o644},
                }


def _configs(
    path: Path, previous: Receipts, selected: set[tuple[str, str]], names: set[str]
) -> tuple[dict[str, Config], Changes]:
    """Plan all owners together against one preimage per shared file."""
    claims = [
        claim for record in previous.values() for claim in record.get("configKeys", [])
    ]
    names.update(
        c["file"]
        for c in claims
        if c["file"] in FILES and (c["package"], c["host"]) in selected
    )
    edits = {}
    changes: Changes = {}
    for name in sorted(names):
        if name not in FILES:
            raise InstallError("unsafe config receipt")
        before = _read(_path(path, name))
        edits[name] = Config(
            name,
            before.data if before else None,
            deepcopy([c for c in claims if c["file"] == name]),
        )
        edits[name].updating = {
            package
            for package, host in selected
            if name in TARGETS.get(host, {}).values()
        }
        changes[name] = (before, None)
    return edits, changes


def _finish_configs(
    edits: dict[str, Config],
    changes: Changes,
    selected: set[tuple[str, str]],
    receipts: Receipts,
) -> None:
    """Commit per-key claims and include the shared files in the same journal."""
    for name, edit in edits.items():
        edit.retire(selected)
        for message in edit.drift:
            print(message, file=sys.stderr)
        before, _ = changes[name]
        data = edit.render()
        changes[name] = (
            before,
            (
                _Image(data, before.mode if before else 0o600)
                if data is not None
                else None
            ),
        )
        for package, record in receipts.items():
            kept = [c for c in record.get("configKeys", []) if c["file"] != name]
            kept.extend(c for c in edit.claims if c["package"] == package)
            if kept:
                record["configKeys"] = sorted(
                    kept, key=lambda c: (c["file"], c["path"])
                )
            else:
                record.pop("configKeys", None)


def _project(
    request: Request,
    result: Plan,
    profile: Profile,
    policy: Policy,
    source: str,
    gateway: Gateway,
    *,
    default: bool,
) -> tuple[
    Profile,
    Changes,
    dict[str, Config],
    Links,
    tuple[Rename, ...],
    dict[str, dict[str, str]],
]:
    """Build the complete operation set without mutating destinations.

    A kept capability a host cannot receive is omitted on that host with
    everything that requires it, and reported, instead of failing the run.
    """
    adapters = dict(_NATIVE)
    if request.scope == "project":
        adapters = {"claude-code": local.Adapter("claude-code", "project")}
    inventory = merge_indexes(item.index for item in result.packages)
    kept = frozenset(result.result.capabilities)
    specialists = _specialists(request, result)
    refused = {
        key: item
        for projected in specialists.values()
        for key, item in projected.items()
        if isinstance(item, str)
    }
    receipts = deepcopy(dict(result.profile.receipts))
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
        if old.get("scope", request.scope) != request.scope:
            raise InstallError("managed scope mismatch")
        touched.update(old.get("paths", {}))
        hosts = sorted(set(request.agents) | set(old.get("hosts", [])))
        if not hosts or not set(hosts) <= DIRECTORIES.keys():
            raise InstallError("select a supported agent with -a")
        if old.get("attestation") == "verified" and package.attestation != "verified":
            raise InstallError("refusing to downgrade an attested install")
        carried = _carried(package, kept)
        for host in hosts:
            delivered.setdefault(host, set()).update(carried)
        targets.append((package, hosts))
    for host, ids in sorted(delivered.items()):
        requested = (
            request.mode if not request.agents or host in request.agents else None
        )
        if request.scope == "project" and host not in adapters:
            raise InstallError(f"unsupported project native-plugin: {host}")
        adapter = adapters.get(host)
        if request.scope == "project":
            requested = "native-plugin"
        existing = any(host in previous.get(item.id, {}) for item, _ in targets)
        if adapter and requested != "user-explode" and ids:
            if adapter.support(
                policy,
                [inventory.capabilities[key] for key in sorted(ids)],
                required=requested == "native-plugin" or existing,
            ):
                modes[host] = "native-plugin"
                continue
        elif requested == "native-plugin" or (existing and requested is None):
            raise InstallError(
                f"no managed native-plugin projection for {host} selection"
            )
        policy.require_modes(host, {"user-explode"})
        modes[host] = "user-explode"
        if policy.strict:
            require_parity(
                host=host,
                mode="user-explode",
                scope="user",
                roles={inventory.capabilities[key]["role"] for key in ids},
            )
    executables = {
        package.id: {
            item["id"]: (item["role"], verified_entries(item, tree), tree)
            for item, tree in executable_files(request.artifacts, package, kept)
        }
        for package, _ in targets
    }
    losses = {
        host: {
            key: reason
            for records in executables.values()
            for key, (role, payload, _) in records.items()
            if key in ids and (reason := loss(host, role, payload))
        }
        for host, ids in delivered.items()
    }
    for host in delivered.keys() & local.ROOTS.keys():
        if modes[host] == "native-plugin":
            for key in delivered[host]:
                attributes = inventory.capabilities[key]["hostAttributes"]
                if attributes and not (
                    host == "claude-code"
                    and all(
                        attr["key"] == "disable-model-invocation" for attr in attributes
                    )
                ):
                    losses[host][key] = "native plugin cannot verify skill restrictions"
    if policy.strict and any(losses.values()):
        raise InstallError(f"strict projection rejected: {losses}")
    omitted = {
        host: omissions(
            inventory=inventory,
            kept=ids,
            host=host,
            refused={**refused, **losses[host]},
        )
        for host, ids in sorted(delivered.items())
    }
    selected = {(package.id, host) for package, hosts in targets for host in hosts}
    names = {
        TARGETS[host][role]
        for package, host in selected
        for key, (role, _, _) in executables[package].items()
        if key not in omitted[host] and modes[host] != "native-plugin"
    }
    rules = (
        decisions(request.repo_root, profile.config)
        if any(executables.values())
        else []
    )
    edits, config_changes = _configs(request.profile_path, previous, selected, names)
    for package_id, host in selected:
        for identity, (kind, _, _) in executables[package_id].items():
            if identity not in omitted[host] and modes[host] != "native-plugin":
                edits[TARGETS[host][kind]].incoming.add(identity)
    for package, hosts in targets:
        native = [adapters[host] for host in hosts if modes[host] == "native-plugin"]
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
        native_config = (
            Config(envelope.directory(package.id) + "/.mcp.json", None, [])
            if "codex" in hosts and modes["codex"] == "native-plugin"
            else None
        )
        for identity, (kind, registrations, tree) in executables[package.id].items():
            for host in hosts:
                if identity in omitted[host]:
                    continue
                directory = (
                    envelope.directory(package.id) + "/payloads"
                    if modes[host] == "native-plugin"
                    else role_directory(role=kind, host=host)
                )
                prefix = f"{directory}/{identity.replace(':','/')}"
                edit = (
                    native_config
                    if native_config and modes[host] == "native-plugin"
                    else edits[TARGETS[host][kind]]
                )
                for registration in registrations:
                    key_name, value = project(host, registration, Path.home() / prefix)
                    edit.put(
                        host=host,
                        owner=identity,
                        package=package.id,
                        key=key_name,
                        value=value,
                        hook=kind == "lifecycle",
                        rules=rules,
                    )
                if any(
                    c["owner"] == identity
                    and package.id in edit.wanted.get(tuple(c["path"]), set())
                    for c in edit.claims
                ):
                    for relative_name, (content, permissions) in tree.items():
                        target = f"{prefix}/{relative_name}"
                        payloads[target] = _Image(content, permissions)
                        files[target] = "sha256:" + hashlib.sha256(content).hexdigest()
                        path_modes[target] = permissions
        for key, role, name, data, mode in entries:
            image = _Image(data, mode)
            digest = "sha256:" + hashlib.sha256(data).hexdigest()
            for host in hosts:
                directory = role_directory(role=role, host=host)
                if key in omitted[host] or directory is None:
                    continue
                if modes[host] == "native-plugin":
                    route = adapters[host]
                    plugin.Adapter(host).validate_skill(name, data)
                    directory = route.directory(package.id)
                relative = directory + "/" + name
                if payloads.setdefault(relative, image) != image:
                    raise InstallError(f"destination collision: {relative}")
                files[relative] = digest
                path_modes[relative] = mode
        if native_config and native_config.claims:
            native_config.retire(selected)
            content = native_config.text.encode()
            files[native_config.name] = "sha256:" + hashlib.sha256(content).hexdigest()
            path_modes[native_config.name] = 0o644
            payloads[native_config.name] = _Image(content)
            receipts[package.id]["configKeys"] = native_config.claims
        for route in native:
            if isinstance(route, local.Adapter):
                generated, version = route.plan(package.id, package.digest, files)
                receipts[package.id][route.name] = version
            else:
                manifest, data, registration = route.plan(
                    package.id, package.digest, files, previous
                )
                generated = {manifest: data}
                receipts[package.id][route.name] = registration
            for manifest, data in generated.items():
                payloads[manifest] = _Image(data)
                files[manifest] = "sha256:" + hashlib.sha256(data).hexdigest()
                path_modes[manifest] = 0o644
        transport, _, ref = source.partition(":")
        receipts[package.id] = {
            **receipts[package.id],
            "transport": transport,
            "ref": ref,
            "version": package.index["engineVersion"],
            "hosts": hosts,
            "mode": "native-plugin" if native else "user-explode",
            "scope": request.scope,
            "paths": files,
            "pathModes": path_modes,
            "defaultSource": default,
            "policyFingerprint": _hash(
                json.dumps(policy.sources, sort_keys=True).encode()
            ),
        }
    for name, hashes in links.items():
        check_store(name, hashes)
    _marketplace(previous, receipts, touched, payloads)
    touched.update(payloads)
    moves = tuple(plan_renames(_claims(previous), _claims(receipts), touched))
    for move in moves:
        if not any(
            move.source + "/SKILL.md" in record.get("paths", {})
            and move.target + "/SKILL.md" in receipts.get(owner, {}).get("paths", {})
            for owner, record in previous.items()
        ):
            raise InstallError(f"skill ownership changed: {move.target}")
    changes = _changes(
        request.profile_path, previous, receipts, touched, payloads, links, moves
    )
    _finish_configs(edits, config_changes, selected, receipts)
    changes.update(config_changes)
    following = replace(
        result.profile,
        receipts=receipts,
        modes=modes,
        gateway_imports=profile.gateway_imports.union(legacy),
    )
    return (
        following,
        changes,
        edits,
        links,
        moves,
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
    check_journal(request.profile_path)
    project = request.scope == "project" and (
        request.mode == "native-plugin"
        or (request.command == Command.UPDATE and request.mode is None)
    )
    user = request.scope == "user" and request.mode in (
        None,
        "user-explode",
        "native-plugin",
    )
    if project and request.profile_path.parent.name != local.project_id():
        raise InstallError("project changed during planning")
    if not (project or user):
        raise InstallError("managed artifact delivery requires --scope user")
    following, changes, edits, links, moves, omitted = _project(
        request, result, profile, policy, source, gateway, default=default
    )
    extra = local.Transition(profile.receipts, following.receipts)
    extra.inspect()
    transition = plugin.Transition.plan(profile, following)
    if transition:
        transition.inspect()
        transition.after.check_duplicates(
            {name for name, (_, after) in changes.items() if after is None}
        )
    else:
        for host, adapter in _NATIVE.items():
            if isinstance(adapter, plugin.Adapter) and any(
                host in following.receipts[item.id] for item in result.packages
            ):
                adapter.verify(following.receipts)
    if not dry_run:
        with profile_lock(request.profile_path):
            if profile != load_profile(request.profile_path):
                raise InstallError("profile changed during install, retry")
            if not project and gateway != pending_imports(profile):
                raise InstallError("gateway ownership changed during install, retry")
            _commit(request.profile_path, following, changes, edits, links, moves)
    return replace(
        result,
        profile=following,
        changed=following != profile,
        omitted=omitted,
        operations=tuple(transition.operations() if transition else [])
        + tuple(extra.operations()),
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
    check_journal(path)
    profile = load_profile(path)
    receipts = deepcopy(dict(profile.receipts))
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
        prefixes = [prefix for host in selected for prefix in host_prefixes(host)]
        prefixes.extend(
            local.ROOTS.get(host, envelope.ROOT) for host in selected & _NATIVE.keys()
        )
        retained = {}
        for name, expected in record["paths"].items():
            if not any(name.startswith(prefix + "/") for prefix in prefixes):
                retained[name] = expected
                continue
            touched.add(name)
        if remaining:
            receipts[key] = {**record, "hosts": remaining, "paths": retained}
            if "configKeys" in record:
                receipts[key]["configKeys"] = [
                    claim
                    for claim in record["configKeys"]
                    if claim["host"] not in selected
                ]
            for host in selected & _NATIVE.keys():
                receipts[key].pop(host, None)
            receipts[key]["mode"] = (
                "native-plugin"
                if _NATIVE.keys() & receipts[key].keys()
                else "user-explode"
            )
            if "pathModes" in record:
                receipts[key]["pathModes"] = {
                    name: record["pathModes"][name] for name in retained
                }
        else:
            del receipts[key], artifacts[key]
    if not removed:
        raise InstallError("no matching managed user installation")
    payloads: dict[str, _Image] = {}
    _marketplace(dict(profile.receipts), receipts, touched, payloads)
    changes = _changes(path, dict(profile.receipts), receipts, touched, payloads, {})
    edits, config_changes = _configs(path, dict(profile.receipts), set(removed), set())
    _finish_configs(edits, config_changes, set(removed), receipts)
    changes.update(config_changes)
    following = replace(profile, receipts=receipts, artifacts=artifacts)
    local.Transition(profile.receipts, following.receipts).inspect()
    if transition := plugin.Transition.plan(profile, following):
        transition.inspect()
    if not dry_run:
        with profile_lock(path):
            if profile != load_profile(path):
                raise InstallError("profile changed during remove, retry")
            _commit(path, following, changes, edits)
    return removed
