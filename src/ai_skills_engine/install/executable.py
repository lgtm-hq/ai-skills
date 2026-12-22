"""Project verified executable registrations without running payload code."""

import shlex
from pathlib import Path
from typing import Any

from ai_skills_engine.executables import EVENTS, ROOT, Entry, entries
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.strict_json import load_object
from ai_skills_engine.tree import files_digest
from ai_skills_engine.trust.surface import extract_surface

TARGETS = {
    "claude-code": {
        "integration": ".claude.json",
        "lifecycle": ".claude/settings.json",
    },
    "cursor": {"integration": ".cursor/mcp.json", "lifecycle": ".cursor/hooks.json"},
    "codex": {"integration": ".codex/config.toml"},
}
FILES = {name for targets in TARGETS.values() for name in targets.values()}
_CURSOR = {
    "session-start": "sessionStart",
    "prompt-submit": "beforeSubmitPrompt",
    "pre-tool": "preToolUse",
    "post-tool": "postToolUse",
    "stop": "stop",
}
type Files = dict[str, tuple[bytes, int]]


def verified_entries(item: Entry, files: Files) -> list[Entry]:
    """Bind the normalized surface and every executable file to the approved digest."""
    data = item["executionSurface"]
    role = item["role"]
    if files_digest(files) != item["treeDigest"] or not any(
        name.endswith(".json")
        and "/" not in name
        and load_object(content, source=name) == data
        for name, (content, _) in files.items()
    ):
        raise InstallError(f"policy-blocked: payload mismatch for {item['id']}")
    result = entries(role, data)
    if extract_surface(role=role, data=data) != item["execSurface"]:
        raise InstallError(
            f"policy-blocked: execution surface mismatch for {item['id']}"
        )
    for entry in result:
        for arg in entry.get("command", []):
            if arg.startswith(ROOT) and arg[len(ROOT) :] not in files:
                raise InstallError(f"missing capability file for {item['id']}")
    return result


def loss(host: str, role: str, items: list[Entry]) -> str | None:
    """Refuse the complete capability when any registration would change semantics."""
    if role not in TARGETS.get(host, {}):
        return f"platform-unavailable: {host} has no verified {role} target"
    for item in items:
        if "unsupported" in item:
            return "platform-unavailable: " + str(item["unsupported"])
        if role == "lifecycle":
            event = item["event"]
            if item["blocking"] != (event in {"prompt-submit", "pre-tool", "stop"}):
                return f"partial: cannot preserve blocking for {event}"
            if "matcher" in item and (
                host == "cursor" or event not in {"pre-tool", "post-tool"}
            ):
                return f"partial: cannot preserve matcher for {event}"
        elif host == "codex" and any(
            v != "${env:" + k + "}" for k, v in item.get("env", {}).items()
        ):
            return "partial: cannot rename Codex environment variables"
        elif (item.get("headers") and item["transport"] == "stdio") or (
            item.get("env") and item["transport"] == "http"
        ):
            return "partial: unsupported transport fields"
    return None


def project(host: str, item: Entry, root: Path) -> tuple[str, dict[str, Any]]:
    """Render one registration with explicit event and secret-reference mappings."""
    argv = [
        str(root / arg[len(ROOT) :]) if arg.startswith(ROOT) else arg
        for arg in item.get("command", [])
    ]
    if "event" in item:
        event = item["event"]
        command = {"command": shlex.join(argv), "timeout": item["timeoutSeconds"]}
        if host == "cursor":
            return _CURSOR[event], command
        return EVENTS[event], {
            "hooks": [{"type": "command", **command}],
            **({"matcher": item["matcher"]} if "matcher" in item else {}),
        }
    config: Entry = (
        {"command": argv[0], "args": argv[1:]} if argv else {"url": item["url"]}
    )
    if host == "claude-code":
        config["type"] = item["transport"]
    for field in ("env", "headers"):
        if values := item.get(field):
            names = {key: value[6:-1] for key, value in values.items()}
            if host == "codex":
                if field == "env":
                    config["env_vars"] = sorted(names)
                else:
                    config["env_http_headers"] = names
            elif host == "claude-code":
                config[field] = {key: "${" + name + "}" for key, name in names.items()}
            else:
                config[field] = values
    return item["server"], config
