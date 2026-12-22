"""Read-only import of global gateway explode ownership into managed installs."""

import hashlib
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.payload import checked_path
from ai_skills_engine.install.profile import DIGEST, Profile
from ai_skills_engine.install.selectors import PACKAGE_ID
from ai_skills_engine.install.strict_json import load_object

DIRECTORIES = {
    "cursor": ".cursor/skills",
    "claude-code": ".claude/skills",
    "codex": ".codex/skills",
    "copilot": ".copilot/skills",
}
type Links = dict[str, dict[str, str]]


@dataclass(frozen=True)
class Gateway:
    """Unmigrated plugins and the authoritative receipt's absolute path records."""

    plugins: dict[str, dict[str, Any]] = field(default_factory=dict)
    paths: dict[str, Any] = field(default_factory=dict)
    managed_paths: frozenset[str] = frozenset()


def pending_imports(profile: Profile) -> Gateway:
    """Prefer a committed user receipt, even an empty one, over a stale v2 lock.

    Args:
        profile: Current managed ownership and completed imports.

    Returns:
        Legacy records awaiting selection and hash verification.
    """
    home = Path.home()
    state = Path(os.environ.get("AI_SKILLS_STATE_DIR") or home / ".ai-skills/state")
    receipt = state / "user/receipt.json"
    for path, version in ((receipt, 1), (home / ".ai-skills/lock.json", 2)):
        if path.is_symlink() or path.is_junction():
            raise InstallError(f"refusing linked gateway records: {path}")
        try:
            document = load_object(path.read_bytes(), source=str(path))
        except FileNotFoundError:
            continue
        if (
            path != receipt
            and type(document.get("version")) is int
            and document["version"] == 1
        ):
            return Gateway()
        if (
            type(document.get("version")) is not int
            or document["version"] != version
            or document.get("scope") != "global"
            or not isinstance(document.get("plugins"), dict)
            or (path == receipt and document.get("root") != str(home.resolve()))
            or not isinstance(document.get("paths", {}), dict)
        ):
            raise InstallError(f"invalid global gateway ownership: restore {path}")
        plugins = {}
        for name, plugin in document["plugins"].items():
            if not isinstance(plugin, dict) or not isinstance(
                plugin.get("vendor"), str
            ):
                raise InstallError(f"invalid gateway plugin {name!r} in {path}")
            key = f"{plugin['vendor']}/{name}"
            if not PACKAGE_ID.fullmatch(key):
                raise InstallError(f"invalid gateway package {key!r} in {path}")
            if (
                key not in profile.gateway_imports
                and "transport" not in profile.receipts.get(key, {})
            ):
                # A migrated mixed package can refresh its file projections.
                # Native registrations and trees stay with the host adapter.
                if path == receipt and str(plugin.get("origin", "")).startswith(
                    "legacy:"
                ):
                    agents = plugin.get("agents")
                    if isinstance(agents, dict) and agents:
                        files = {
                            host: agent
                            for host, agent in agents.items()
                            if not isinstance(agent, dict)
                            or agent.get("mode") != "native-plugin"
                        }
                        if not files:
                            continue
                        plugin = {**plugin, "agents": files}
                plugins[key] = plugin
        managed = frozenset(
            name
            for record in profile.receipts.values()
            for name in record.get("paths", {})
        )
        return Gateway(plugins, document.get("paths", {}), managed)
    return Gateway()


def unlinked(root: Path, relative: str) -> Path:
    """Reject linked components below a trusted root.

    Args:
        root: Trusted directory.
        relative: POSIX relative path.

    Returns:
        Confined destination.
    """
    for part in checked_path(relative).split("/"):
        root /= part
        if root.is_symlink() or root.is_junction():
            raise InstallError(f"refusing linked destination: {root}")
    return root


def store_paths(name: str) -> tuple[Path, Path]:
    """Derive both ends of a gateway skill link without following the link.

    Args:
        name: Home-relative host skill directory.

    Returns:
        Host destination and canonical shared store directory.
    """
    parent, _, skill = checked_path(name).rpartition("/")
    if parent not in DIRECTORIES.values():
        raise InstallError(f"invalid gateway link: {name}")
    home = Path.home()
    return unlinked(home, parent) / skill, unlinked(home, ".agents/skills/" + skill)


def _fail_walk(error: OSError) -> None:
    """Reject unreadable gateway store directories instead of skipping them."""
    raise InstallError(f"unreadable gateway store: {error.filename}") from error


def check_store(name: str, hashes: dict[str, str]) -> tuple[Path, Path]:
    """Verify the original shared files before detaching or restoring a link.

    Args:
        name: Home-relative host skill directory.
        hashes: Gateway file digests relative to the store skill.

    Returns:
        Host path and verified store.
    """
    destination, store = store_paths(name)
    if not isinstance(hashes, dict) or not hashes:
        raise InstallError(f"missing gateway hashes for {name}")
    if not store.is_dir():
        raise InstallError(f"edited gateway store: restore {store} before retrying")
    expected = {checked_path(child) for child in hashes}
    expected_dirs = {
        parent
        for child in expected
        for parent in Path(child).parents
        if parent != Path()
    }
    for root, dirs, files in os.walk(store, followlinks=False, onerror=_fail_walk):
        root_path = Path(root)
        for entry in dirs:
            candidate = root_path / entry
            if candidate.is_symlink() or candidate.is_junction():
                raise InstallError(f"refusing linked destination: {candidate}")
            if candidate.relative_to(store) not in expected_dirs:
                raise InstallError(
                    f"unowned path in gateway store: move {candidate} before retrying"
                )
        for entry in files:
            candidate = root_path / entry
            if candidate.is_symlink() or candidate.is_junction():
                raise InstallError(f"refusing linked destination: {candidate}")
            if candidate.relative_to(store).as_posix() not in expected:
                raise InstallError(
                    f"unowned path in gateway store: move {candidate} before retrying"
                )
    for child, digest in hashes.items():
        path = unlinked(store, child)
        if (
            not path.is_file()
            or hashlib.sha256(path.read_bytes()).hexdigest() != digest
        ):
            raise InstallError(f"edited gateway store: restore {path} before retrying")
    return destination, store


type _Claims = dict[Path, dict[str, str]]


def ownership(
    gateway: Gateway, selected: set[str]
) -> tuple[dict[str, dict[str, Any]], Links]:
    """Cross-check selected plugin claims against the single gateway path owner.

    Args:
        gateway: Parsed global state.
        selected: Verified package identities.

    Returns:
        Previous projections and the unique links to detach transactionally.
    """
    claims: _Claims = {}
    records = {}
    links: Links = {}
    for key in sorted(selected & gateway.plugins.keys()):
        local: Links = {}
        records[key] = _projection(gateway, key, local, claims)
        for name, hashes in local.items():
            if links.setdefault(name, hashes) != hashes:
                raise InstallError(f"destination collision: {name}")
    for path, owners in claims.items():
        if len(set(owners.values())) != 1:
            raise InstallError(f"destination collision: {path}")
        if str(path) in gateway.paths:
            entry = gateway.paths[str(path)]
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("owner"), str)
                or entry["owner"] not in owners
                or entry.get("hash") != owners[entry["owner"]]
            ):
                raise InstallError(f"conflicting gateway ownership: reconcile {path}")
    return records, links


def _projection(
    gateway: Gateway, key: str, links: Links, claims: _Claims
) -> dict[str, Any]:
    """Translate a selected explode record without trusting its filesystem roots."""
    plugin = gateway.plugins[key]
    agents = plugin.get("agents")
    if not isinstance(agents, dict) or not agents:
        raise InstallError(
            f"missing gateway agents for {key}, repair with the old gateway"
        )
    paths = {}
    owner = key.split("/")[1]
    for host, agent in agents.items():
        if (
            host not in DIRECTORIES
            or not isinstance(agent, dict)
            or agent.get("projector", plugin.get("projector")) != "explode"
            or agent.get("mode", "user-explode") != "user-explode"
            or agent.get("scope", "user") != "user"
            or agent.get("root") != str(Path.home() / DIRECTORIES[host])
            or not isinstance(agent.get("files"), dict)
            or not agent["files"]
        ):
            raise InstallError(
                f"{key}: repair or remove {host} with the previous gateway first"
            )
        for relative, digest in agent["files"].items():
            skill, _, child = checked_path(relative).partition("/")
            if (
                not child
                or not isinstance(digest, str)
                or not DIGEST.fullmatch("sha256:" + digest)
            ):
                raise InstallError(f"invalid gateway file or hash: {relative}")
            name = f"{DIRECTORIES[host]}/{skill}"
            # A prior import may have replaced this shared link or file.
            # Delivery checks the current receipt and on-disk image instead.
            if f"{name}/{child}" in gateway.managed_paths:
                continue
            dest = unlinked(Path.home(), DIRECTORIES[host]) / skill
            if dest.is_symlink():
                _, store = store_paths(name)
                if os.readlink(dest) != str(store):
                    raise InstallError(f"unexpected gateway link: restore {dest}")
                link_hash = hashlib.sha256(f"symlink:{store}".encode()).hexdigest()
                claims.setdefault(dest, {})[owner] = link_hash
                claims.setdefault(store / child, {})[owner] = digest
                links.setdefault(name, {})[child] = digest
            else:
                if str(dest) in gateway.paths:
                    raise InstallError(f"gateway skill link was replaced: {dest}")
                claims.setdefault(dest / child, {})[owner] = digest
                paths[f"{name}/{child}"] = "sha256:" + digest
    return {"hosts": sorted(agents), "paths": paths}
