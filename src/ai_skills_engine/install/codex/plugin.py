"""Plan and compensate local plugin transitions around journaled file writes."""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ai_skills_engine.frontmatter import PORTABLE_SKILL_FIELDS
from ai_skills_engine.install.codex import envelope, host
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.gateway import unlinked
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import Profile
from ai_skills_engine.parity import runtime
from ai_skills_engine.trust.frontmatter import parse_frontmatter

type Receipts = Mapping[str, dict[str, Any]]
type Files = dict[str, tuple[str, int]]


def _supported(policy: Policy, items: list[Mapping[str, Any]]) -> None:
    """Require a current verified cell and preservation of each selected skill."""
    policy.require_modes("codex", {"native-plugin"})
    if not items or any(
        item["role"] not in {"skill", "integration"} or item["hostAttributes"]
        for item in items
    ):
        raise InstallError(
            "Codex native-plugin cannot preserve selected roles or host restrictions"
        )
    if any(item["role"] == "skill" for item in items):
        runtime.require_parity(
            host="codex",
            roles={"skill"},
            mode="native-plugin",
            scope="user",
            verified=True,
        )
    if policy.strict and any(item["role"] == "integration" for item in items):
        raise InstallError(
            "partial: Codex native MCP discovery does not verify invocation"
        )
    if not host.probe():
        raise InstallError("Codex plugin marketplace unavailable")


def _hash(data: bytes) -> str:
    """Return a receipt digest."""
    return "sha256:" + hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class Adapter:
    """User-only destination for verified artifacts with compensating recovery."""

    name: str = "codex"
    root: str = envelope.ROOT

    def support(
        self, policy: Policy, items: list[Mapping[str, Any]], *, required: bool
    ) -> bool:
        """Permit fallback only for a new, implicit choice of mode."""
        # Only an explicit route may use discovery-only MCP evidence.
        if not required and any(item["role"] == "integration" for item in items):
            return False
        try:
            _supported(policy, items)
        except InstallError:
            if required:
                raise
            return False
        return True

    def validate_skill(self, name: str, data: bytes) -> None:
        """Check the delivered frontmatter even if an index omitted a restriction."""
        if not name.casefold().endswith("/skill.md"):
            return
        if name.count("/") != 1 or not name.endswith("/SKILL.md"):
            raise InstallError(f"unlisted {self.name} skill document: {name}")
        fields = parse_frontmatter(text=data.decode(), required=True)
        # Claude defines this boolean control and receives the original bytes.
        if (
            self.name == "claude-code"
            and fields
            and isinstance(fields.get("disable-model-invocation"), bool)
        ):
            fields.pop("disable-model-invocation")
        if not fields or not fields.keys() <= PORTABLE_SKILL_FIELDS:
            raise InstallError(f"unverified {self.name} skill attributes: {name}")

    def directory(self, package: str) -> str:
        """Project skill trees under the local plugin, never the upstream source."""
        return envelope.directory(package) + "/skills"

    def plan(
        self,
        package: str,
        digest: str,
        paths: dict[str, str],
        previous: Receipts,
    ) -> tuple[str, bytes, dict[str, Any]]:
        """Build the filtered envelope and registration receipt before any write."""
        prefix = envelope.directory(package) + "/"
        selected = {name: pin for name, pin in paths.items() if name.startswith(prefix)}
        if not selected:
            raise InstallError("empty Codex native plugin")
        version, data = envelope.plugin(package, digest, selected)
        owned = next(
            (
                record[self.name]["marketplaceOwned"]
                for record in previous.values()
                if self.name in record
            ),
            None,
        )
        return (
            prefix + envelope.MANIFEST,
            data,
            {
                "version": version,
                "marketplaceOwned": not host.config()[0] if owned is None else owned,
            },
        )

    def verify(self, receipts: Receipts) -> None:
        """Check sources, registrations and cached bytes even on no-op refreshes."""
        state = State.read(receipts)
        Transition(state, state).inspect()
        state.check_duplicates()
        host.verify(state.versions)


def manifest(receipts: Receipts) -> bytes | None:
    """Regenerate the shared index from all surviving owners."""
    names = [
        envelope.plugin_name(key)
        for key, record in receipts.items()
        if "codex" in record
    ]
    return envelope.marketplace(names) if names else None


def _tree(path: Path, *, cache: bool = False) -> Files:
    """Inventory a source or cache without following links or skipping errors."""
    files: Files = {}

    def visit(folder: Path) -> None:
        for entry in folder.iterdir():
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode) and not entry.is_junction():
                size = len(files)
                visit(entry)
                if cache and size == len(files):
                    raise InstallError(f"unowned directory in Codex cache: {entry}")
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                relative = entry.relative_to(path).as_posix()
                files[relative] = (
                    _hash(entry.read_bytes()),
                    info.st_mode & 0o777 if os.name != "nt" else 0o644,
                )
            else:
                raise InstallError(f"linked or unsafe Codex path: {entry}")

    if path.exists():
        visit(path)
        if cache and not files:
            raise InstallError(f"unowned empty Codex cache: {path}")
    return files


@dataclass(frozen=True)
class State:
    """Expected registrations and source hashes derived from managed receipts."""

    versions: dict[str, str]
    files: Files
    owned: bool

    @classmethod
    def read(cls, receipts: Receipts) -> State:
        """Bind every registration to its own filtered tree and the shared index."""
        versions = {}
        files: Files = {}
        ownership = set()
        market = manifest(receipts)
        for key, record in receipts.items():
            meta = record.get("codex")
            if meta is None:
                continue
            ownership.add(meta["marketplaceOwned"])
            name = envelope.plugin_name(key)
            versions[name] = meta["version"]
            prefix = envelope.directory(key) + "/"
            skills = {}
            for path, digest in record["paths"].items():
                if path.startswith(envelope.ROOT + "/"):
                    if (
                        path.startswith((prefix + "skills/", prefix + "payloads/"))
                        or path == prefix + ".mcp.json"
                    ):
                        skills[path] = digest
                    elif path not in (envelope.MARKET, prefix + envelope.MANIFEST):
                        raise InstallError("invalid Codex source path")
                    mode = record["pathModes"][path] if os.name != "nt" else 0o644
                    files[path.removeprefix(envelope.ROOT + "/")] = (digest, mode)
            version, data = envelope.plugin(key, record["digest"], skills)
            if (
                not skills
                or versions[name] != version
                or not market
                or record["paths"].get(prefix + envelope.MANIFEST) != _hash(data)
                or record["paths"].get(envelope.MARKET) != _hash(market)
                or len(ownership) != 1
            ):
                raise InstallError("invalid Codex native receipt")
        return cls(versions, files, True in ownership)

    def cache(self, name: str) -> Files:
        """Codex removes the whole plugin cache, so guard every version."""
        prefix = f"plugins/{name}/"
        return {
            self.versions[name] + "/" + path.removeprefix(prefix): image
            for path, image in self.files.items()
            if path.startswith(prefix)
        }

    def check_duplicates(self, retiring: set[str] | None = None) -> None:
        """Refuse a retained loose copy, including another package's shared claim."""
        for path in self.files:
            parts = path.split("/")
            if len(parts) != 5 or parts[2] != "skills" or parts[-1] != "SKILL.md":
                continue
            for base in (".codex/skills", ".agents/skills"):
                name = f"{base}/{parts[3]}/SKILL.md"
                loose = unlinked(Path.home(), name)
                if loose.exists() and name not in (retiring or set()):
                    raise InstallError(f"duplicate Codex skill: {loose}")

    def check_source(self) -> None:
        """Reject foreign content anywhere Codex might copy or discover."""
        if _tree(host.root()) != self.files:
            raise InstallError("unowned, missing or edited Codex marketplace files")


@dataclass(frozen=True)
class Transition:
    """Remove old registrations before file edits and add new ones afterwards."""

    before: State
    after: State

    @classmethod
    def plan(cls, previous: Profile, following: Profile) -> Transition | None:
        """Build a reversible operation from validated profiles, never stored argv."""
        before, after = State.read(previous.receipts), State.read(following.receipts)
        if before == after:
            return None
        return cls(before, after)

    def preserve_marketplace(self) -> Transition:
        """A concurrent registration must survive compensation and crash recovery."""
        return Transition(replace(self.before, owned=False), self.after)

    @property
    def borrowed(self) -> bool:
        """An existing registration is never added or removed by this adapter."""
        return any(
            bool(state.versions) and not state.owned
            for state in (self.before, self.after)
        )

    def inspect(self, *, partial: bool = False) -> dict[str, str]:
        """Accept only the expected config and cache or a known interrupted step."""
        market, enabled = host.config()
        if not partial:
            self.before.check_source()
        if (
            (
                not partial
                and (
                    enabled != self.before.versions.keys()
                    or market != (self.borrowed or bool(enabled))
                )
            )
            or (not market and (enabled or self.borrowed))
            or not enabled <= self.before.versions.keys() | self.after.versions.keys()
        ):
            raise InstallError("unowned or edited Codex registration")
        names = self.before.versions.keys() | self.after.versions.keys()
        cache_root = unlinked(Path.home(), host.CACHE)
        if cache_root.exists() and any(
            entry.name not in names for entry in cache_root.iterdir()
        ):
            raise InstallError("unowned plugin in Codex marketplace cache")
        installed = {}
        for name in sorted(names):
            cache = _tree(unlinked(Path.home(), f"{host.CACHE}/{name}"), cache=True)
            if name not in enabled and not cache:
                continue
            for state in (self.before, self.after) if partial else (self.before,):
                if (
                    name in enabled
                    and name in state.versions
                    and state.cache(name) == cache
                ):
                    installed[name] = state.versions[name]
                    break
            else:
                raise InstallError(f"unowned or edited Codex cache: {name}")
        return installed

    def operations(self) -> list[dict[str, Any]]:
        """Describe registration changes and their inverses without storing argv."""
        steps = []
        for name, version in sorted(self.before.versions.items()):
            if self.after.versions.get(name) != version:
                steps.append({"plugin": name, "remove": version, "undo": "add"})
        if not self.before.versions and self.after.owned:
            steps.append(
                {"marketplace": str(host.root()), "add": "ai-skills", "undo": "remove"}
            )
        if not self.after.versions and self.before.owned:
            steps.append(
                {"marketplace": str(host.root()), "remove": "ai-skills", "undo": "add"}
            )
        for name, version in sorted(self.after.versions.items()):
            if self.before.versions.get(name) != version:
                steps.append({"plugin": name, "add": version, "undo": "remove"})
        return steps

    def detach(self, *, partial: bool = False) -> None:
        """Retire changed versions before any replacement or loose skill write."""
        installed = self.inspect(partial=partial)
        for name, version in installed.items():
            if self.after.versions.get(name) != version:
                host.change(name, version, add=False)
                if name in host.config()[1]:
                    raise InstallError("Codex plugin removal incomplete")
        if not self.after.versions and not self.borrowed:
            market, enabled = host.config()
            if enabled:
                raise InstallError("refusing to unregister a marketplace still in use")
            if market:
                host.register(add=False)

    def attach(self, *, recovering: bool = False) -> None:
        """Publish only a complete source, then verify registration and snapshot."""
        self.after.check_source()
        self.after.check_duplicates()
        market, enabled = host.config()
        if not recovering and not self.before.versions and market and not self.borrowed:
            raise host.ExistingMarketplace("Codex marketplace appeared during install")
        if self.after.versions and not market:
            if self.borrowed:
                raise InstallError("missing external Codex marketplace")
            host.register(add=True)
        for name, version in sorted(self.after.versions.items()):
            if name not in enabled:
                self.after.check_source()
                registered, installed = host.config()
                if not registered or name in installed:
                    raise InstallError("Codex registration changed during install")
                if _tree(unlinked(Path.home(), f"{host.CACHE}/{name}"), cache=True):
                    raise InstallError(f"unowned Codex cache: {name}")
                host.change(name, version, add=True)
        reverse = Transition(self.after, self.before)
        reverse.inspect()
        if self.after.versions:
            host.verify(self.after.versions)
