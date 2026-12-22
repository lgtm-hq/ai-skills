"""Decode declarative hook and MCP payloads without invoking their commands."""

import json
import re
import shlex
from functools import cache
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from jsonschema import Draft202012Validator

from ai_skills_engine.trust.surface import secret_references

EVENTS = {
    "session-start": "SessionStart",
    "prompt-submit": "UserPromptSubmit",
    "pre-tool": "PreToolUse",
    "post-tool": "PostToolUse",
    "stop": "Stop",
}
ROOT = "${CAPABILITY_ROOT}/"
PLUGIN = "${CLAUDE_PLUGIN_ROOT}/"
type Entry = dict[str, Any]


@cache
def validator(role: str) -> Draft202012Validator:
    """Load a standalone payload definition from the bundled manifest schema."""
    schema = Path(__file__).parent / "manifest/ai-skills.v1.schema.json"
    defs = json.loads(schema.read_bytes())["$defs"]
    return Draft202012Validator(defs[role])


def _command(argv: list[str]) -> None:
    """Permit direct scripts or a bare interpreter with capability-local files."""
    for index, word in enumerate(argv):
        if word.startswith(ROOT) and all(
            re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", part)
            for part in word[len(ROOT) :].split("/")
        ):
            continue
        if index == 0 and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]*[0-9.]*", word):
            continue
        if (
            index
            and re.fullmatch(r"--?[a-zA-Z0-9_-]+", word)
            and word
            not in {
                "-c",
                "-e",
                "--eval",
                "--command",
                "-m",
            }
        ):
            continue
        raise ValueError("hook path must stay inside ${CAPABILITY_ROOT}")
    if not any(word.startswith(ROOT) for word in argv):
        raise ValueError("hook requires a file inside ${CAPABILITY_ROOT}")


def _hooks_shape(data: Entry) -> bool:
    """Check actual event registrations, not literal command mentions.

    Args:
        data: Parsed configuration.

    Returns:
        Whether the configuration declares events and nonempty command hooks.
    """
    events = data.get("hooks")
    if not isinstance(events, dict) or not events:
        return False
    for event, registrations in events.items():
        if (
            not isinstance(event, str)
            or not event
            or not isinstance(registrations, list)
            or not registrations
        ):
            return False
        for registration in registrations:
            if not isinstance(registration, dict):
                return False
            hooks = registration.get("hooks")
            if not isinstance(hooks, list) or not hooks:
                return False
            if not all(
                isinstance(hook, dict)
                and hook.get("type") == "command"
                and isinstance(hook.get("command"), str)
                and bool(hook["command"].strip())
                for hook in hooks
            ):
                return False
    return True


def _integration_shape(data: Entry) -> bool:
    """Check declared MCP commands/endpoints without invoking either.

    Args:
        data: Parsed configuration.

    Returns:
        Whether all named servers declare a command or endpoint.
    """
    servers = data.get("mcpServers")
    return (
        isinstance(servers, dict)
        and bool(servers)
        and all(
            isinstance(name, str)
            and bool(name)
            and isinstance(server, dict)
            and any(
                isinstance(server.get(key), str) and bool(server[key].strip())
                for key in ("command", "url")
            )
            for name, server in servers.items()
        )
    )


def _hook(event: str, matcher: str | None, hook: Entry) -> Entry:
    """Translate a Claude command, preserving its exact trust input separately."""
    if (
        set(hook) - {"command", "type", "timeout", "async"}
        or type(hook.get("async", False)) is not bool
    ):
        raise ValueError("unsupported hook fields")
    if "\\" in hook["command"]:
        raise ValueError("hook path must stay inside ${CAPABILITY_ROOT}")
    argv = shlex.split(hook["command"])
    if not argv:
        raise ValueError("empty hook command")
    # Older, opaque pathless shell declarations remain inspectable for trust
    # and migration. They have no portable file and are never projected.
    if not any(c in hook["command"] for c in "/\\$~.`"):
        return {"unsupported": "no capability-local hook script", "event": event}
    argv = [word.replace(PLUGIN + "hooks/", ROOT) for word in argv]
    _command(argv)
    neutral = next((name for name, native in EVENTS.items() if native == event), None)
    if not neutral:
        return {"unsupported": "unknown event", "event": event}
    return {
        "command": argv,
        "event": neutral,
        "blocking": neutral not in {"session-start", "post-tool"}
        and not hook.get("async"),
        "timeoutSeconds": hook.get("timeout", 600),
        **({"matcher": matcher} if matcher is not None else {}),
        **({"unsupported": "asynchronous hook"} if hook.get("async") else {}),
    }


def _server(name: str, server: Entry) -> Entry:
    """Normalize a Claude named server without silently dropping options."""
    result = dict(server)
    kind = result.pop("type", "http" if "url" in result else "stdio")
    if "command" in result:
        args = result.pop("args", [])
        if not isinstance(args, list):
            raise ValueError("MCP command and args must be strings")
        result["command"] = [
            arg.replace(PLUGIN, ROOT) if isinstance(arg, str) else arg
            for arg in [result["command"], *args]
        ]
    if "server" in result or "transport" in result or "unsupported" in result:
        raise ValueError("ambiguous MCP definition")
    return {"server": name, "transport": kind, **result}


def entries(role: str, data: Entry) -> list[Entry]:
    """Validate neutral entries and translate legacy plugin documents.

    Args:
        role: Executable role.
        data: Duplicate-key checked configuration.

    Returns:
        Neutral registrations or explicit losses for legacy-only semantics.

    Raises:
        ValueError: For unsafe paths, secrets or malformed registrations.
    """
    secret_references(data)
    check = _hooks_shape if role == "lifecycle" else _integration_shape
    if ("hooks" in data or "mcpServers" in data) and not check(data):
        raise ValueError(f"Invalid {role} configuration shape")
    if role == "lifecycle" and "hooks" in data:
        if set(data) - {"hooks", "description"}:
            raise ValueError("unsupported hooks configuration")
        result: list[Entry] = []
        for event, registrations in data["hooks"].items():
            for registration in registrations:
                if set(registration) - {"matcher", "hooks"}:
                    raise ValueError("unsupported registration fields")
                result.extend(
                    _hook(event, registration.get("matcher"), hook)
                    for hook in registration["hooks"]
                )
    elif role == "integration" and "mcpServers" in data:
        if set(data) != {"mcpServers"}:
            raise ValueError("unsupported MCP configuration")
        result = [_server(name, server) for name, server in data["mcpServers"].items()]
    else:
        result = [data]
    for item in result:
        if item is not data and "unsupported" in item:
            continue
        if not validator(role).is_valid(item):
            raise ValueError(f"Invalid {role} configuration shape")
        if role == "lifecycle":
            _command(item["command"])
        elif "url" in item:
            url = urlsplit(item["url"])
            if not url.hostname or url.username is not None:
                raise ValueError("invalid MCP endpoint")
    return result


def entrypoint(source: Path, role: str) -> Path:
    """Find a standalone JSON file or a directory's conventional entrypoint."""
    if source.is_file():
        return source
    return source / ("hooks.json" if role == "lifecycle" else ".mcp.json")
