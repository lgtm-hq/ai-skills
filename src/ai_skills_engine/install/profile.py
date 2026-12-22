"""Machine-local consumer profile: pins, excludes, origin denies and modes.

``~/.config/ai-skills/selection.yaml`` (or ``$XDG_CONFIG_HOME/ai-skills/``
when that is absolute) records one digest pin per installed package artifact
plus the consumer's excludes and denies, so ``update`` replays them, and the
delivery mode chosen per host (``modes``, written by the gateway; #581).
Reading is strict; writes are atomic (temporary file, fsync, rename).
"""

import os
import re
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, get_args

import yaml

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.install.codex import envelope
from ai_skills_engine.install.config_keys import overrides
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.executable import TARGETS
from ai_skills_engine.install.policy import Document, validate_policy
from ai_skills_engine.install.selectors import (
    CAPABILITY_ID,
    PACKAGE_ID,
    Selector,
    SelectorKind,
    make_selector,
    parse_origin,
)
from ai_skills_engine.manifest.identity import Mode
from ai_skills_engine.registry.registry import load_unique_yaml_text

PROFILE_API_VERSION = "ai-skills.dev/selection/v1"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# The gateway's host table (npm/ai-skills/lib/adapters/*/host.ts); a test
# keeps the two in step so both readers accept the same profiles.
PROFILE_HOSTS = frozenset({"claude-code", "codex", "copilot", "cursor"})
MODES = frozenset(get_args(Mode.__value__))
_KEYS = frozenset(
    {
        "apiVersion",
        "artifacts",
        "exclude",
        "deny",
        "modes",
        "policy",
        "receipts",
        "overrides",
        "gatewayImports",
    }
)


@dataclass(frozen=True)
class Profile:
    """Typed consumer profile.

    Attributes:
        gateway_imports: Bundles already migrated, including subsequent removals.
        receipts: Digest-bound attestation state, committed atomically with pins.
        artifacts: Pinned digest per qualified package ID.
        exclude: Persisted capability and package excludes.
        deny: Persisted origin denies.
        modes: Delivery mode per host ID.
        policy: Optional restrictions authored by the consumer.
    """

    artifacts: Mapping[str, str] = field(default_factory=dict)
    exclude: tuple[Selector, ...] = ()
    deny: tuple[str, ...] = ()
    modes: Mapping[str, Mode] = field(default_factory=dict)
    policy: Document | None = None
    receipts: Mapping[str, dict[str, Any]] = field(default_factory=dict)
    config: tuple[dict[str, Any], ...] = ()
    gateway_imports: frozenset[str] = frozenset()


def default_path(*, env: Mapping[str, str], home: Path) -> Path:
    """Locate the profile without touching the filesystem.

    Args:
        env: Process environment.
        home: User home directory.

    Returns:
        Profile path.
    """
    config = env.get("XDG_CONFIG_HOME", "")
    base = Path(config) if config and Path(config).is_absolute() else home / ".config"
    return base / "ai-skills" / "selection.yaml"


def _excludes(value: object) -> tuple[Selector, ...]:
    """Parse ``exclude`` entries of the form ``{capability: id}``/``{package: id}``.

    Args:
        value: Raw YAML value.

    Returns:
        Validated selectors.

    Raises:
        InstallError: For any other shape.
    """
    if not isinstance(value, list):
        raise InstallError("profile exclude must be a list")
    result = []
    for item in value:
        if not isinstance(item, dict) or len(item) != 1:
            raise InstallError("profile exclude entries need exactly one key")
        ((kind, ident),) = item.items()
        if kind not in {member.value for member in SelectorKind}:
            raise InstallError(f"unknown profile exclude kind {kind!r}")
        if not isinstance(ident, str):
            raise InstallError(f"profile exclude {kind} must be a string")
        result.append(make_selector(SelectorKind(kind), ident))
    return tuple(result)


def _denies(value: object) -> tuple[str, ...]:
    """Parse ``deny`` entries of the form ``{origin: locator}``.

    Args:
        value: Raw YAML value.

    Returns:
        Validated origins.

    Raises:
        InstallError: For any other shape.
    """
    if not isinstance(value, list):
        raise InstallError("profile deny must be a list")
    result = []
    for item in value:
        if not isinstance(item, dict) or set(item) != {"origin"}:
            raise InstallError("profile deny entries must be {origin: <locator>}")
        if not isinstance(item["origin"], str):
            raise InstallError("profile deny origin must be a string")
        result.append(parse_origin(item["origin"]))
    return tuple(result)


def _artifacts(value: object) -> dict[str, str]:
    """Parse ``artifacts`` pins.

    Args:
        value: Raw YAML value.

    Returns:
        Digest by package ID.

    Raises:
        InstallError: For a malformed package ID or digest.
    """
    if not isinstance(value, dict):
        raise InstallError("profile artifacts must be a mapping")
    for key, pin in value.items():
        if not isinstance(key, str) or not PACKAGE_ID.fullmatch(key):
            raise InstallError(f"profile artifacts: invalid package ID {key!r}")
        if not isinstance(pin, str) or not DIGEST.fullmatch(pin):
            raise InstallError(f"profile artifacts.{key}: expected sha256:<64 hex>")
    return dict(value)


def _managed(record: dict[str, Any]) -> bool:
    """Require the complete managed receipt before trusting any owned paths."""
    return (
        set(record) - {"pathModes", "codex", "configKeys", "cursor", "claude-code"}
        == {
            "digest",
            "attestation",
            "hosts",
            "mode",
            "scope",
            "paths",
            "transport",
            "ref",
            "version",
            "policyFingerprint",
            "defaultSource",
        }
        and record["transport"] in ("npm", "git", "file", "release-asset")
        and record["scope"] in ("user", "project")
        and isinstance(record["defaultSource"], bool)
        and all(
            isinstance(record[key], str) and record[key]
            for key in ("ref", "version", "policyFingerprint")
        )
        and isinstance(record["hosts"], list)
        and bool(record["hosts"])
        and all(
            isinstance(host, str) and host in PROFILE_HOSTS for host in record["hosts"]
        )
        and isinstance(record["paths"], dict)
        and (
            "pathModes" not in record
            or (
                isinstance(record["pathModes"], dict)
                and record["pathModes"].keys() == record["paths"].keys()
                and all(
                    type(mode) is int and mode in (0o644, 0o755)
                    for mode in record["pathModes"].values()
                )
            )
        )
        and all(
            isinstance(name, str) and isinstance(pin, str) and DIGEST.fullmatch(pin)
            for name, pin in record["paths"].items()
        )
    )


def _route(record: dict[str, Any]) -> bool:
    """Bind native metadata to a host and scope before trusting any paths."""
    from ai_skills_engine.install.native import ROOTS

    if record["scope"] == "project" and (
        record["hosts"] != ["claude-code"]
        or "claude-code" not in record
        or "configKeys" in record
        or any(
            not path.startswith(ROOTS["claude-code"] + "/") for path in record["paths"]
        )
    ):
        return False
    for host, root in ROOTS.items():
        if host in record:
            if (
                host not in record["hosts"]
                or "pathModes" not in record
                or not isinstance(record[host], str)
                or not envelope.VERSION.fullmatch(record[host])
            ):
                return False
        elif any(path.startswith(root + "/") for path in record["paths"]):
            return False
    if "codex" not in record:
        mode = "native-plugin" if ROOTS.keys() & record.keys() else "user-explode"
        return record["mode"] == mode and not any(
            path.startswith(envelope.ROOT + "/") for path in record["paths"]
        )
    meta = record["codex"]
    return (
        record["mode"] == "native-plugin"
        and "codex" in record["hosts"]
        and "pathModes" in record
        and isinstance(meta, dict)
        and set(meta) == {"version", "marketplaceOwned"}
        and isinstance(meta["marketplaceOwned"], bool)
        and isinstance(meta["version"], str)
        and bool(envelope.VERSION.fullmatch(meta["version"]))
    )


def _claims_valid(package: str, record: dict[str, Any]) -> bool:
    """Bind every config receipt to a known file, namespace and executable owner."""
    claims = record.get("configKeys", [])
    if not isinstance(claims, list):
        return False
    seen = set()
    for claim in claims:
        if not isinstance(claim, dict) or set(claim) != {
            "host",
            "owner",
            "package",
            "path",
            "file",
            "hash",
            "previousHash",
            "created",
        }:
            return False
        owner = claim["owner"]
        host = claim["host"]
        if (
            not isinstance(owner, str)
            or not CAPABILITY_ID.fullmatch(owner)
            or host not in record["hosts"]
            or claim["package"] != package
        ):
            return False
        role = owner.split(":")[1].split("/")[0]
        target = TARGETS.get(host, {}).get(role)
        if not target:
            return False
        if host == "codex" and "codex" in record:
            target = envelope.directory(package) + "/.mcp.json"
        path = claim["path"]
        if not isinstance(path, list) or not all(
            isinstance(s, str) and s for s in path
        ):
            return False
        if role == "lifecycle":
            if len(path) != 3 or path[0] != "hooks" or path[2] != claim["hash"]:
                return False
        elif len(path) != 2 or path[0] != (
            "mcp_servers" if target.endswith(".toml") else "mcpServers"
        ):
            return False
        if target != claim["file"] or (target, *path) in seen:
            return False
        seen.add((target, *path))
        if not isinstance(claim["created"], list) or not all(
            isinstance(k, str)
            and (
                k in {"", "hooks", "mcpServers"}
                or (k == "version" and target == ".cursor/hooks.json")
                or k.startswith("hooks.")
            )
            for k in claim["created"]
        ):
            return False
        if not isinstance(claim["hash"], str) or not DIGEST.fullmatch(claim["hash"]):
            return False
        prior = claim["previousHash"]
        if prior is not None and (
            not isinstance(prior, str) or not DIGEST.fullmatch(prior)
        ):
            return False
    return True


def _receipts(value: object, pins: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Reject detached or malformed records without using them as trust inputs."""
    if not isinstance(value, dict):
        raise InstallError("profile receipts must be a mapping")
    for package, record in value.items():
        if (
            package not in pins
            or not isinstance(record, dict)
            or (
                set(record) != {"digest", "attestation"}
                and not (
                    _managed(record)
                    and _route(record)
                    and _claims_valid(package, record)
                )
            )
            or record["digest"] != pins[package]
            or record["attestation"] not in ("verified", "none")
        ):
            raise InstallError(f"invalid artifact receipt for {package}")
    return value


def _modes(value: object) -> dict[str, Mode]:
    """Parse ``modes``: a delivery mode per host ID.

    Args:
        value: Raw YAML value.

    Returns:
        Mode by host ID.

    Raises:
        InstallError: For an unknown host or a value that is not a known mode.
    """
    if not isinstance(value, dict):
        raise InstallError("profile modes must be a mapping")
    for host, mode in value.items():
        if not isinstance(host, str) or host not in PROFILE_HOSTS:
            raise InstallError(f"profile modes: unknown host {host!r}")
        if not isinstance(mode, str) or mode not in MODES:
            raise InstallError(
                f"profile modes.{host}: expected one of {', '.join(sorted(MODES))}",
            )
    return dict(value)


def _present(document: dict[object, object], key: str, empty: object) -> object:
    """Return a field's raw value, mapping only absent or ``null`` to empty.

    Args:
        document: Parsed profile mapping.
        key: Field name.
        empty: Empty value of the field's type.

    Returns:
        The raw value for strict type validation, or ``empty``.
    """
    value = document.get(key)
    return empty if value is None else value


def parse_profile(text: str, *, source: str) -> Profile:
    """Parse profile text strictly.

    ``artifacts``, ``exclude``, ``deny`` and ``modes`` may be absent or an
    explicit YAML ``null`` (an empty value, as written by ``key:`` with
    nothing after it); both mean empty. Any other value must have the field's
    type: a falsy ``0``, ``""`` or ``false`` is rejected, never coerced.

    Args:
        text: YAML document.
        source: Label used in diagnostics.

    Returns:
        Typed profile.

    Raises:
        InstallError: For unknown keys, versions or bad values.
    """
    try:
        document = load_unique_yaml_text(text=text, source=source)
    except ValueError as error:
        raise InstallError(str(error)) from error
    if not isinstance(document, dict):
        raise InstallError(f"{source}: expected a mapping")
    unknown = sorted(set(document) - _KEYS, key=str)
    if unknown:
        raise InstallError(f"{source}: unknown key(s) {', '.join(map(str, unknown))}")
    if document.get("apiVersion") != PROFILE_API_VERSION:
        raise InstallError(f"{source}: apiVersion must be {PROFILE_API_VERSION}")
    try:
        artifacts = _artifacts(_present(document, "artifacts", {}))
        imported = document.get("gatewayImports", [])
        if not isinstance(imported, list) or not all(
            isinstance(key, str) and PACKAGE_ID.fullmatch(key) for key in imported
        ):
            raise InstallError("invalid gatewayImports")
        return Profile(
            config=tuple(overrides(document.get("overrides", {}))),
            gateway_imports=frozenset(imported),
            artifacts=artifacts,
            receipts=_receipts(document.get("receipts", {}), artifacts),
            exclude=_excludes(_present(document, "exclude", [])),
            deny=_denies(_present(document, "deny", [])),
            policy=(
                validate_policy(document["policy"], source=source)
                if "policy" in document
                else None
            ),
            modes=_modes(_present(document, "modes", {})),
        )
    except InstallError as error:
        raise InstallError(f"{source}: {error}") from error


def load_profile(path: Path) -> Profile:
    """Read the profile, treating an absent file as empty.

    Args:
        path: Profile path.

    Returns:
        Typed profile.

    Raises:
        InstallError: If the profile exists but cannot be read or decoded.
    """
    try:
        try:
            path.lstat()
        except FileNotFoundError:
            return Profile()
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        raise InstallError(f"{path}: unreadable profile ({error})") from error
    return parse_profile(text, source=str(path))


def dump_profile(profile: Profile) -> bytes:
    """Serialize a profile deterministically.

    Args:
        profile: Typed profile.

    Returns:
        UTF-8 YAML with sorted pins, excludes and denies.
    """
    document = {
        "apiVersion": PROFILE_API_VERSION,
        "artifacts": dict(sorted(profile.artifacts.items())),
        "exclude": [{str(item.kind): item.id} for item in sorted(set(profile.exclude))],
        "deny": [{"origin": origin} for origin in sorted(set(profile.deny))],
        "modes": dict(sorted(profile.modes.items())),
    }
    if profile.config:
        document["overrides"] = {"config": list(profile.config)}
    if profile.gateway_imports:
        document["gatewayImports"] = sorted(profile.gateway_imports)
    if profile.receipts:
        document["receipts"] = dict(sorted(profile.receipts.items()))
    if profile.policy is not None:
        document["policy"] = profile.policy
    return yaml.safe_dump(document, sort_keys=False).encode("utf-8")


LOCK_WAIT_SECONDS = 10.0
LOCK_STALE_SECONDS = 60.0

# Profile lock protocol, shared with npm/ai-skills/lib/profile.ts:
#
# * ``<profile>.lock`` holds the writer's token while it reads, merges and
#   writes the profile.
# * Every change to the lock path (creating it, removing a stale one, the
#   token-checked release) happens inside ``<profile>.lock.guard``, an
#   exclusively created file held for a few file operations only. Checking
#   the lock and acting on it is therefore atomic: no successor can take the
#   lock between a breaker's age check and its unlink, and a release never
#   removes a lock another writer took after a stale break.
# * The guard is never taken over: its age cannot show that the holder has
#   exited (a paused holder may still resume and act). It is held only
#   around those few operations, never across a writer's callback. If it is
#   still held when the wait runs out, the writer fails closed with a busy
#   error naming the guard, so an operator can remove one a crashed process
#   left behind.


def _create_exclusive(path: Path, token: str) -> bool:
    """Create ``path`` holding ``token``, or report that it already exists.

    Args:
        path: File to create.
        token: Content.

    Returns:
        Whether this call created the file.
    """
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(descriptor, "w") as handle:
        handle.write(token)
    return True


def _age(path: Path) -> float | None:
    """Seconds since ``path`` was written, or None when it is absent.

    Args:
        path: File.

    Returns:
        Age in seconds, or None.
    """
    try:
        return time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return None


def _read_token(path: Path) -> str | None:
    """A lock file's token, or None when it is absent.

    Args:
        path: Lock file.

    Returns:
        Content, or None.
    """
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def _new_token() -> str:
    """A token unique to this writer.

    Returns:
        Token text.
    """
    return f"{os.getpid()} {time.time_ns()} {os.urandom(8).hex()}\n"


@contextmanager
def _guard(lock: Path, deadline: float) -> Iterator[None]:
    """Hold ``<lock>.guard`` for one short check-and-act on the lock.

    Args:
        lock: Lock path.
        deadline: ``time.monotonic()`` value after which waiting stops.

    Yields:
        Nothing; the guard is held inside the ``with`` block.

    Raises:
        InstallError: When the guard stays held past the deadline.
    """
    guard = lock.with_name(f"{lock.name}.guard")
    token = _new_token()
    while not _create_exclusive(guard, token):
        if time.monotonic() > deadline:
            raise InstallError(
                f"{lock} is busy: another writer holds {guard}. If no ai-skills "
                f"process is running, a crashed one left it behind; remove {guard} "
                "and retry"
            )
        time.sleep(0.01)
    try:
        yield
    finally:
        if _read_token(guard) == token:
            guard.unlink(missing_ok=True)


@contextmanager
def profile_lock(path: Path) -> Iterator[None]:
    """Hold ``<profile>.lock``, the lock the gateway's mode writer takes too.

    Args:
        path: Profile path.

    Yields:
        Nothing; the lock is held inside the ``with`` block.

    Raises:
        InstallError: When another writer holds the lock for too long.
    """
    lock = path.with_name(f"{path.name}.lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_WAIT_SECONDS
    token = _new_token()
    while True:
        with _guard(lock, deadline):
            age = _age(lock)
            if age is not None and age > LOCK_STALE_SECONDS:
                # A writer that held the lock this long is gone.
                lock.unlink(missing_ok=True)
                age = None
            if age is None and _create_exclusive(lock, token):
                break
        if time.monotonic() > deadline:
            raise InstallError(f"{path} is locked by another writer ({lock})")
        time.sleep(0.05)
    try:
        yield
    finally:
        try:
            with _guard(lock, time.monotonic() + LOCK_WAIT_SECONDS):
                # Only this writer's lock: a successor's is never removed.
                if _read_token(lock) == token:
                    lock.unlink(missing_ok=True)
        except InstallError:
            # The lock stays and goes stale; nothing else can be done safely.
            pass


def write_profile(path: Path, profile: Profile) -> None:
    """Publish the profile atomically under the shared profile lock.

    Keep the latest gateway modes and consumer-authored policy under the
    lock, including edits made during verification.

    Args:
        path: Profile path.
        profile: Profile to persist.
    """
    with profile_lock(path):
        if path.exists():
            current = load_profile(path)
            profile = replace(profile, modes=dict(current.modes), policy=current.policy)
        atomic_write(path=path, data=dump_profile(profile))
