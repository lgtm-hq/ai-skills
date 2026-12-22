"""The Codex CLI boundary. No shell, text matching or direct config edits."""

import os
import shutil
import subprocess  # nosec B404 - fixed plugin commands only
import tomllib
from pathlib import Path
from typing import Any

from ai_skills_engine.install.codex.envelope import ROOT
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.gateway import unlinked
from ai_skills_engine.install.strict_json import load_object

CACHE = ".codex/plugins/cache/ai-skills"
type Document = dict[str, Any]


class ExistingMarketplace(InstallError):
    """The host observed a registration this transaction did not create."""


def root() -> Path:
    """Use the physical root Codex records, rejecting redirected destinations."""
    return unlinked(Path.home(), ROOT).resolve()


def config() -> tuple[bool, set[str]]:
    """Check only the local marketplace and its exact plugin tables.

    Returns:
        Presence of the local registration and enabled plugin names.

    Raises:
        InstallError: For redirected or unexpected host state.
    """
    home = Path.home()
    configured = os.environ.get("CODEX_HOME")
    if configured and Path(configured) != home / ".codex":
        raise InstallError("Codex native delivery requires CODEX_HOME=~/.codex")
    path = unlinked(home, ".codex/config.toml")
    unlinked(home, CACHE)
    try:
        if path.stat().st_nlink != 1 or not path.is_file():
            raise InstallError("unsafe Codex configuration file")
        with path.open("rb") as stream:
            data = tomllib.load(stream)
    except FileNotFoundError:
        data = {}
    markets = data.get("marketplaces", {})
    plugins = data.get("plugins", {})
    if not isinstance(markets, dict) or not isinstance(plugins, dict):
        raise InstallError("malformed Codex configuration")
    market = markets.get("ai-skills")
    if market is not None and (
        not isinstance(market, dict)
        or {k: v for k, v in market.items() if k != "last_updated"}
        != {"source_type": "local", "source": str(root())}
    ):
        raise InstallError("unowned or edited Codex marketplace")
    names = set()
    for key, entry in plugins.items():
        if key.endswith("@ai-skills"):
            if entry != {"enabled": True} or entry["enabled"] is not True:
                raise InstallError("edited Codex plugin configuration")
            names.add(key.removesuffix("@ai-skills"))
    return market is not None, names


def run(*args: str) -> Document:
    """Run one bounded command from the user home, outside the consumer repo.

    Args:
        *args: Fixed subcommand and validated local identifiers.

    Returns:
        Strictly decoded JSON response.

    Raises:
        InstallError: For any missing, stale or failed CLI.
    """
    binary = shutil.which("codex")
    if not binary:
        raise InstallError("Codex CLI unavailable")
    try:
        result = subprocess.run(  # nosec B603 - no shell, validated argv
            [os.path.abspath(binary), "plugin", *args, "--json"],
            cwd=Path.home(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise InstallError(f"Codex plugin {args[0]} failed") from error
    return load_object(result.stdout, source="Codex plugin")


def probe() -> bool:
    """Require a working JSON marketplace command, independently of parity."""
    try:
        config()
        result = run("marketplace", "list")
        return isinstance(result.get("marketplaces"), list)
    except (ValueError, OSError):
        return False


def register(*, add: bool) -> None:
    """Add or release the local marketplace, validating the claimed effect."""
    result = (
        run("marketplace", "add", str(root()))
        if add
        else run("marketplace", "remove", "ai-skills")
    )
    if add and result.get("alreadyAdded") is True:
        raise ExistingMarketplace("Codex marketplace was added concurrently")
    if result.get("marketplaceName") != "ai-skills" or (
        add
        and (
            result.get("alreadyAdded") is not False
            or result.get("installedRoot") != str(root())
        )
    ):
        raise InstallError("unexpected Codex marketplace response")


def change(name: str, version: str, *, add: bool) -> None:
    """Install or remove one namespaced plugin and check the returned identity."""
    key = f"{name}@ai-skills"
    result = run("add" if add else "remove", key)
    if result.get("pluginId") != key or (add and result.get("version") != version):
        raise InstallError("unexpected Codex plugin response")


def verify(versions: dict[str, str]) -> None:
    """Check only this marketplace, never an unscoped remote listing."""
    rows = run("list", "--marketplace", "ai-skills").get("installed")
    if not isinstance(rows, list) or len(rows) != len(versions):
        raise InstallError("unexpected Codex installed plugin list")
    pending = dict(versions)
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("name"), str):
            raise InstallError("malformed Codex plugin listing")
        name = row["name"]
        if (
            name not in pending
            or row.get("pluginId") != f"{name}@ai-skills"
            or row.get("marketplaceName") != "ai-skills"
            or row.get("version") != pending.pop(name)
            or row.get("installed") is not True
            or row.get("enabled") is not True
            or row.get("source")
            != {"source": "local", "path": str(root() / "plugins" / name)}
        ):
            raise InstallError(
                "Codex plugin not installed and enabled from the local source"
            )
