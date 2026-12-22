"""Offline Claude CLI fixture for scoped plugin state transitions."""

import json
import shutil
import sys
from pathlib import Path
from typing import Any


def read(path: Path) -> dict[str, Any]:
    """Read an optional host state table."""
    return json.loads(path.read_bytes()) if path.exists() else {}


def write(path: Path, data: dict[str, Any]) -> None:
    """Persist the host-visible results of a command."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def main() -> None:
    """Emulate the scope flags, settings, installation records and retained cache."""
    _, command, *args, flag, scope = sys.argv[1:]
    if flag != "--scope" or scope not in ("user", "project"):
        raise ValueError("missing scope")
    home = Path.home()
    if (scope == "user") != (Path.cwd() == home):
        raise ValueError("wrong cwd")
    settings = Path.cwd() / ".claude/settings.json"
    plugins = home / ".claude/plugins"
    markets = plugins / "known_marketplaces.json"
    installed = plugins / "installed_plugins.json"
    config, known, state = read(settings), read(markets), read(installed)
    declarations = config.setdefault("extraKnownMarketplaces", {})
    enabled = config.setdefault("enabledPlugins", {})
    rows = state.setdefault("plugins", {})
    if command == "marketplace":
        action, target = args
        if action == "add":
            name = read(Path(target) / ".claude-plugin/marketplace.json")["name"]
            declarations[name] = {"source": {"source": "directory", "path": target}}
            known[name] = {**declarations[name], "installLocation": target}
        else:
            del known[target], declarations[target]
    elif command == "install":
        identity = args[0]
        plugin, market = identity.split("@")
        root = Path(known[market]["installLocation"])
        entry = read(root / ".claude-plugin/marketplace.json")["plugins"][0]
        source = root / entry["source"]
        version = read(source / ".claude-plugin/plugin.json")["version"]
        cache = plugins / "cache" / market / plugin / version
        shutil.copytree(source, cache, dirs_exist_ok=True)
        rows[identity] = [
            {
                "scope": scope,
                "installPath": str(cache),
                "version": version,
                "projectPath": str(Path.cwd()),
            }
        ]
        enabled[identity] = True
    elif command == "uninstall":
        del rows[args[0]], enabled[args[0]]
    else:
        raise ValueError("unexpected command")
    write(settings, config)
    write(markets, known)
    write(installed, state)


if __name__ == "__main__":
    main()
