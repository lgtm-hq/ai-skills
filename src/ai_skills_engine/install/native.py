"""Receipt-bound Cursor drops and scoped local Claude Code marketplaces."""

import hashlib
import os
import shutil
import subprocess  # nosec B404 - fixed host and Git queries only
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ai_skills_engine.install.codex import envelope, plugin
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.gateway import unlinked
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.strict_json import load_object
from ai_skills_engine.parity.runtime import require_parity

ROOTS = {
    "claude-code": ".ai-skills/marketplaces/claude-code",
    "cursor": ".cursor/plugins/local",
}
SETTINGS = ".claude/settings.json"


def project_id() -> str:
    """Bind the destination to the physical checkout, including its identity."""
    from ai_skills_engine.install.cli import _consumer_root

    root = _consumer_root().resolve(strict=True)
    info = root.stat()
    return hashlib.sha256(f"{root}:{info.st_dev}:{info.st_ino}".encode()).hexdigest()


def scoped_path(path: Path, scope: str | None) -> Path:
    """Keep independent pins and transactions for every project."""
    if scope == "project":
        return path.parent / "projects" / project_id() / path.name
    return path


def _run(binary: str, *args: str, cwd: Path) -> bytes:
    """Run only derived arguments and fail closed on missing tools or errors."""
    executable = shutil.which(binary)
    if not executable:
        raise InstallError(f"{binary} unavailable for native plugin")
    try:
        return subprocess.run(  # nosec B603 - fixed commands, validated package names
            [os.path.abspath(executable), *args],
            cwd=cwd,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=30,
        ).stdout
    except (OSError, subprocess.SubprocessError) as error:
        raise InstallError(f"{binary} {args[0]} failed") from error


def _read(path: Path) -> dict[str, Any]:
    """Only trust regular, single-link JSON configuration files."""
    if not path.exists():
        return {}
    if not path.is_file() or path.stat().st_nlink != 1:
        raise InstallError(f"unsafe Claude configuration: {path}")
    return load_object(path.read_bytes(), source=str(path))


@dataclass(frozen=True)
class Adapter:
    """Explicit native delivery of filtered skills only."""

    name: str
    scope: str

    @property
    def root(self) -> str:
        """Isolate local marketplace sources by registration scope."""
        if self.name == "cursor":
            return ROOTS[self.name]
        return (
            ROOTS[self.name]
            + "/"
            + (project_id() if self.scope == "project" else "user")
        )

    def support(
        self, policy: Policy, items: list[Mapping[str, Any]], *, required: bool
    ) -> bool:
        """Preserve existing file defaults and never silently downgrade updates."""
        if not required:
            return False
        policy.require_modes(self.name, {"native-plugin"})
        if policy.strict:
            require_parity(
                host=self.name,
                roles={item["role"] for item in items},
                mode="native-plugin",
                scope=self.scope,
                verified=True,
            )
        if self.name == "cursor":
            if self.scope == "project":
                raise InstallError(
                    "adapter-missing: Cursor does not load project native plugins"
                )
            if (
                os.getenv("AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS", "true")
                != "true"
            ):
                raise InstallError(
                    "policy-blocked: Cursor local plugin imports disabled"
                )
        if any(item["role"] != "skill" for item in items):
            raise InstallError(f"{self.name} native-plugin requires skills only")
        return True

    def directory(self, package: str) -> str:
        """Return the only allowed skill destination for this package."""
        return (
            self.base(package)
            + ("/plugin" if self.name == "claude-code" else "")
            + "/skills"
        )

    def base(self, package: str) -> str:
        """Partition managed sources by plugin name."""
        return self.root + "/" + envelope.plugin_name(package)

    def plan(
        self, package: str, digest: str, paths: dict[str, str]
    ) -> tuple[dict[str, bytes], str]:
        """Bind generated metadata to the selected bytes and artifact."""
        base = self.base(package)
        prefix = self.directory(package) + "/"
        selected = {k: v for k, v in paths.items() if k.startswith(prefix)}
        if not selected:
            raise InstallError(f"empty {self.name} plugin")
        version = (
            "0.0.0-a"
            + hashlib.sha256(
                envelope._render({"pin": digest, "files": selected})
            ).hexdigest()
        )
        name = envelope.plugin_name(package)
        manifest = envelope._render(
            {"name": name, "description": package, "version": version}
        )
        if self.name == "cursor":
            return {
                f"{base}/.{kind}-plugin/plugin.json": manifest
                for kind in ("claude", "cursor")
            }, version
        marketplace = envelope._render(
            {
                "name": _market(base),
                "owner": {"name": package.split("/")[0]},
                "plugins": [
                    {
                        "name": name,
                        "source": "./plugin",
                        "description": package,
                        "version": version,
                    }
                ],
            }
        )
        return {
            base + "/plugin/.claude-plugin/plugin.json": manifest,
            base + "/.claude-plugin/marketplace.json": marketplace,
        }, version


def _market(base: str) -> str:
    """Use one unambiguous registration per package and scope."""
    return "ai-skills-" + hashlib.sha256(base.encode()).hexdigest()[:24]


@dataclass(frozen=True)
class Tree:
    """An expected source tree and its optional Claude registration."""

    adapter: Adapter
    base: str
    version: str
    files: plugin.Files

    def cwd(self) -> Path:
        """Check the pinned project and tracked-file guard before every host call."""
        from ai_skills_engine.install.cli import _consumer_root

        home = Path.home()
        if (
            Path(os.getenv("CLAUDE_CONFIG_DIR", str(home / ".claude")))
            != home / ".claude"
        ):
            raise InstallError("native delivery requires CLAUDE_CONFIG_DIR=~/.claude")
        if self.adapter.scope == "user":
            return home
        root = _consumer_root().resolve(strict=True)
        if not self.base.startswith(self.adapter.root + "/"):
            raise InstallError("Claude project identity changed")
        if (root / ".git").exists() and _run(
            "git", "ls-files", "-z", "--", SETTINGS, cwd=root
        ):
            raise InstallError(f"policy-blocked: tracked {SETTINGS}")
        return root

    @property
    def identity(self) -> str:
        """Derive the CLI argument solely from a checked plugin directory."""
        return self.base.split("/")[-1] + "@" + _market(self.base)

    def status(self) -> tuple[bool, bool]:
        """Reject foreign registrations, scope drift and redirected marketplaces."""
        home = Path.home()
        cwd = self.cwd()
        settings = _read(unlinked(cwd, SETTINGS))
        markets = _read(unlinked(home, ".claude/plugins/known_marketplaces.json"))
        installed = _read(unlinked(home, ".claude/plugins/installed_plugins.json")).get(
            "plugins", {}
        )
        enabled = settings.get("enabledPlugins", {})
        declared = settings.get("extraKnownMarketplaces", {})
        if not all(isinstance(obj, dict) for obj in (installed, enabled, declared)):
            raise InstallError("invalid Claude registration tables")
        name = _market(self.base)
        market = name in declared
        active = self.identity in enabled
        source = {"source": "directory", "path": str(unlinked(home, self.base))}
        if (
            (market and (name not in markets or declared[name] != {"source": source}))
            or (
                name in markets
                and (
                    not isinstance(markets[name], dict)
                    or markets[name].get("source") != source
                    or markets[name].get("installLocation") != source["path"]
                )
            )
            or any(
                key.endswith("@" + name) and key != self.identity
                for key in (*enabled, *installed)
            )
        ):
            raise InstallError("unowned or edited Claude marketplace")
        if active != (self.identity in installed) or (
            active and (not market or enabled[self.identity] is not True)
        ):
            raise InstallError("edited Claude plugin registration")
        if active:
            records = installed[self.identity]
            if (
                not isinstance(records, list)
                or len(records) != 1
                or not isinstance(records[0], dict)
            ):
                raise InstallError("ambiguous Claude registration")
            row = records[0]
            if (
                row.get("scope") != self.adapter.scope
                or row.get("version") != self.version
                or row.get("installPath") != str(self.cache())
                or (
                    self.adapter.scope == "project"
                    and row.get("projectPath") != str(cwd)
                )
            ):
                raise InstallError("unowned Claude registration")
        return market, active

    def cache(self) -> Path:
        """Return the version-specific host cache path."""
        name, market = self.identity.split("@")
        return unlinked(
            Path.home(), f".claude/plugins/cache/{market}/{name}/{self.version}"
        )

    def check_cache(self, *, active: bool) -> None:
        """Claude retains orphaned caches after uninstall. Never reuse edited bytes."""
        files = plugin._tree(self.cache())
        if not active:
            files.pop(".orphaned_at", None)
        if (files or active) and files != {
            k.removeprefix("plugin/"): v
            for k, v in self.files.items()
            if k.startswith("plugin/")
        }:
            raise InstallError("unowned or edited Claude cache")

    def change(self, *, add: bool) -> None:
        """Resume from a completed CLI step, including failure after mutation."""
        market, active = self.status()
        self.check_cache(active=active)

        def invoke(*args: str) -> None:
            """Recheck the project guard immediately before each CLI mutation."""
            _run(
                "claude", "plugin", *args, "--scope", self.adapter.scope, cwd=self.cwd()
            )

        if add and not market:
            invoke("marketplace", "add", str(unlinked(Path.home(), self.base)))
            if self.status() != (True, False):
                raise InstallError("Claude marketplace registration incomplete")
        if active != add:
            invoke("install" if add else "uninstall", self.identity)
        if not add and market and self.status() == (True, False):
            invoke("marketplace", "remove", _market(self.base))
        if self.status() != (add, add):
            raise InstallError("Claude registration incomplete")
        self.check_cache(active=add)


def trees(receipts: plugin.Receipts) -> dict[str, Tree]:
    """Rebuild and validate every native envelope from the receipt."""
    result = {}
    for package, record in receipts.items():
        paths = record.get("paths", {})
        for host, root in ROOTS.items():
            owned = {k for k in paths if k.startswith(root + "/")}
            if host not in record and not owned:
                continue
            adapter = Adapter(host, record["scope"])
            base = adapter.base(package)
            generated, version = adapter.plan(package, record["digest"], paths)
            skills = {
                k for k in owned if k.startswith(adapter.directory(package) + "/")
            }
            if (
                base in result
                or record.get(host) != version
                or owned != skills | generated.keys()
                or any(
                    paths[k] != plugin._hash(data) or record["pathModes"][k] != 0o644
                    for k, data in generated.items()
                )
            ):
                raise InstallError(f"invalid {host} native receipt")
            files = {
                k.removeprefix(base + "/"): (
                    paths[k],
                    record["pathModes"][k] if os.name != "nt" else 0o644,
                )
                for k in owned
            }
            result[base] = Tree(adapter, base, version, files)
    return result


class Transition:
    """Preflight sources and compensate only changed registrations."""

    def __init__(self, previous: plugin.Receipts, following: plugin.Receipts) -> None:
        self.before = trees(previous)
        self.after = trees(following)

    def inspect(self, *, partial: bool = False) -> None:
        """Refuse unexpected files anywhere a host might load them."""
        for base in sorted(self.before.keys() | self.after.keys()):
            old, new = self.before.get(base), self.after.get(base)
            actual = plugin._tree(unlinked(Path.home(), base))
            expected = old.files if old else {}
            if partial:
                if any(
                    value
                    not in (expected.get(key), new.files.get(key) if new else None)
                    for key, value in actual.items()
                ):
                    raise InstallError(f"unowned plugin file: {base}")
            elif actual != expected:
                raise InstallError(f"unowned, missing or edited native plugin: {base}")
            tree = self.before.get(base) or self.after[base]
            if tree.adapter.name == "claude-code":
                if not shutil.which("claude"):
                    raise InstallError("Claude CLI unavailable")
                if partial:
                    tree.cwd()
                elif tree.status() != (bool(old), bool(old)):
                    raise InstallError("unowned or missing Claude registration")
                if not partial and old:
                    old.check_cache(active=True)
                if new and new != old:
                    new.check_cache(active=False)

    def operations(self) -> list[dict[str, str]]:
        """Show host changes in the dry run without persisting command strings."""
        return [
            {
                "plugin": tree.identity,
                "scope": tree.adapter.scope,
                action: tree.version,
                "undo": undo,
            }
            for source, target, action, undo in (
                (self.before, self.after, "remove", "add"),
                (self.after, self.before, "add", "remove"),
            )
            for base, tree in sorted(source.items())
            if tree != target.get(base) and tree.adapter.name == "claude-code"
        ]

    def detach(self, *, partial: bool = False) -> None:
        """Unregister the departing version before changing any source files."""
        for base, tree in sorted(self.before.items()):
            new = self.after.get(base)
            if tree.adapter.name == "claude-code" and tree != new:
                if partial and new:
                    try:
                        if new.status() == (True, True):
                            new.check_cache(active=True)
                            continue
                    except InstallError:
                        pass
                tree.change(add=False)

    def attach(self) -> None:
        """Verify source bytes immediately before registration and after delivery."""
        for base, tree in sorted(self.after.items()):
            if tree != self.before.get(base) and tree.adapter.name == "claude-code":
                if plugin._tree(unlinked(Path.home(), base)) != tree.files:
                    raise InstallError("Claude source changed during install")
                tree.change(add=True)
        for base in self.before.keys() - self.after.keys():
            if plugin._tree(unlinked(Path.home(), base)):
                raise InstallError(f"plugin removal incomplete: {base}")
        self.before = self.after
        self.inspect()

    def check_journal(self, records: dict[str, Any]) -> None:
        """Bind every changed native file and mode to both receipt images."""
        import base64

        def images(trees: dict[str, Tree]) -> plugin.Files:
            return {
                f"{base}/{key}": image
                for base, tree in trees.items()
                for key, image in tree.files.items()
            }

        old, new = images(self.before), images(self.after)
        keys = {
            key
            for key in records
            if any(key.startswith(root + "/") for root in ROOTS.values())
        }
        if keys != {
            key for key in old.keys() | new.keys() if old.get(key) != new.get(key)
        }:
            raise InstallError("native journal paths do not match receipts")
        for key in keys:
            record = records[key]
            preimage = record["before"]
            before = (
                (
                    plugin._hash(base64.b64decode(preimage, validate=True)),
                    record.get("beforeMode"),
                )
                if preimage is not None
                else None
            )
            after = (
                (record["after"], record.get("afterMode"))
                if record["after"] is not None
                else None
            )
            if before != new.get(key) or after != old.get(key):
                raise InstallError("native journal does not match receipt")
