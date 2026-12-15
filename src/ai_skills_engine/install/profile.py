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
from typing import get_args

import yaml

from ai_skills_engine.atomic_write import atomic_write
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.selectors import (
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
_KEYS = frozenset({"apiVersion", "artifacts", "exclude", "deny", "modes"})


@dataclass(frozen=True)
class Profile:
    """Typed consumer profile.

    Attributes:
        artifacts: Pinned digest per qualified package ID.
        exclude: Persisted capability and package excludes.
        deny: Persisted origin denies.
        modes: Delivery mode per host ID.
    """

    artifacts: Mapping[str, str] = field(default_factory=dict)
    exclude: tuple[Selector, ...] = ()
    deny: tuple[str, ...] = ()
    modes: Mapping[str, Mode] = field(default_factory=dict)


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
        return Profile(
            artifacts=_artifacts(_present(document, "artifacts", {})),
            exclude=_excludes(_present(document, "exclude", [])),
            deny=_denies(_present(document, "deny", [])),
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
    if not path.exists():
        return Profile()
    try:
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
    return yaml.safe_dump(document, sort_keys=False).encode("utf-8")


LOCK_WAIT_SECONDS = 10.0
LOCK_STALE_SECONDS = 60.0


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
    # Release removes the lock only while it still carries this token, so a
    # writer whose lock was broken as stale never removes its successor's.
    token = f"{os.getpid()} {time.time_ns()} {os.urandom(8).hex()}\n"
    while True:
        try:
            descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except FileNotFoundError:
                continue
            if age > LOCK_STALE_SECONDS:
                _break_stale_lock(lock)
                continue
            if time.monotonic() > deadline:
                raise InstallError(
                    f"{path} is locked by another writer ({lock})"
                ) from None
            time.sleep(0.05)
            continue
        with os.fdopen(descriptor, "w") as handle:
            handle.write(token)
        break
    try:
        yield
    finally:
        try:
            if lock.read_text(encoding="utf-8") == token:
                lock.unlink(missing_ok=True)
        except FileNotFoundError:
            pass


def _break_stale_lock(lock: Path) -> None:
    """Remove a stale lock without ever removing a replacement.

    Only the holder of ``<lock>.break`` (created exclusively) may break it,
    and it re-checks the lock's age under that guard: a stale lock cannot be
    replaced while it still exists, so the check and the removal see the
    same lock.

    Args:
        lock: Lock path.
    """
    breaker = lock.with_name(f"{lock.name}.break")
    try:
        descriptor = os.open(breaker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        try:
            if time.time() - breaker.stat().st_mtime > LOCK_STALE_SECONDS:
                breaker.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
        return
    os.close(descriptor)
    try:
        try:
            if time.time() - lock.stat().st_mtime > LOCK_STALE_SECONDS:
                lock.unlink(missing_ok=True)
        except FileNotFoundError:
            pass
    finally:
        breaker.unlink(missing_ok=True)


def write_profile(path: Path, profile: Profile) -> None:
    """Publish the profile atomically under the shared profile lock.

    The engine never changes ``modes`` (the gateway records them), so the
    modes already on disk when the lock is taken are kept rather than the
    ones read at the start of a long install.

    Args:
        path: Profile path.
        profile: Profile to persist.
    """
    with profile_lock(path):
        if path.exists():
            profile = replace(profile, modes=dict(load_profile(path).modes))
        atomic_write(path=path, data=dump_profile(profile))
