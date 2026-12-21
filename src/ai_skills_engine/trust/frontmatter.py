"""Classify executable Markdown frontmatter in skills and agents (ADR 0011).

Hosts read keys such as ``hooks``, ``mcpServers``, ``permissionMode`` and
privileged ``tools``/``allowed-tools`` grants from a skill or agent's YAML
frontmatter. Any of these makes the definition a trust-gated executable
surface. Parsing fails closed so parser quirks cannot hide such a key.
"""

import json
import re
from typing import Any

from ai_skills_engine.frontmatter import split_frontmatter
from ai_skills_engine.registry.registry import load_unique_yaml_text
from ai_skills_engine.trust.surface import (
    extract_surface,
    launchers,
    secret_references,
)

FRONTMATTER = "frontmatter"
# Normalized spellings: case, whitespace, ``-`` and ``_`` are ignored.
_GATED = frozenset({"hooks", "mcpservers", "permissionmode"})
_TOOLS = frozenset({"tools", "allowedtools"})
# Tools that only read local files or ask. Every other name, including unknown
# names, wildcards, shell, file writes, subagents, MCP tools and network tools
# such as WebFetch and WebSearch (which can carry workspace data out in a URL
# or query), is privileged.
_READ_ONLY = frozenset(
    {
        "read",
        "glob",
        "grep",
        "ls",
        "notebookread",
        "todoread",
        "todowrite",
        "askuserquestion",
    }
)
# A tool name: letters, digits and the punctuation real names and wildcards use.
_TOOL_NAME = re.compile(r"[A-Za-z0-9_*.:-]+")
# Keys that mark a mapping as one server definition rather than named servers.
_SERVER_KEYS = frozenset({"command", "url", "type"})
# Hook types and the one field that names what each runs or calls.
_HOOK_FIELDS = {
    "command": "command",
    "http": "url",
    "prompt": "prompt",
    "agent": "prompt",
}


def _normalize(key: str) -> str:
    """Fold a frontmatter key to the spelling used for classification."""
    return re.sub(r"[\s_-]", "", key).casefold()


def parse_frontmatter(*, text: str, required: bool) -> dict[str, Any] | None:
    """Parse frontmatter strictly, refusing anything a host might read differently.

    Args:
        text: Full Markdown document.
        required: Whether a document without frontmatter is an error.

    Returns:
        The string-keyed mapping, or ``None`` when optional and absent.

    Raises:
        ValueError: For a byte order mark, an unclosed or indented fence,
            invalid YAML, duplicate keys (also after normalization) or a
            non-mapping root.
    """
    if text.startswith("\ufeff"):
        raise ValueError("frontmatter must not follow a byte order mark")
    frontmatter, _body = split_frontmatter(text)
    if frontmatter is None:
        if required or text.lstrip().startswith("---"):
            raise ValueError("missing or unclosed YAML frontmatter")
        return None
    data = load_unique_yaml_text(text=frontmatter, source="frontmatter")
    if not isinstance(data, dict) or not all(isinstance(key, str) for key in data):
        raise ValueError("Frontmatter must be a string-keyed mapping")
    seen: set[str] = set()
    for key in data:
        if _normalize(key) in seen:
            raise ValueError(f"ambiguous frontmatter key: {key!r}")
        seen.add(_normalize(key))
    return data


def _tool_specs(text: str) -> list[str]:
    """Split a tool grant string into specs, consuming every character.

    Specs are separated by commas, whitespace or both, as hosts accept
    ``Read, Grep`` and ``Read(./src/**) Bash(git:*)`` alike. Each spec is a
    name with an optional balanced parenthesized scope, which may itself
    contain spaces or commas.

    Args:
        text: ``tools`` or ``allowed-tools`` scalar or one list item.

    Returns:
        Spec names in order.

    Raises:
        ValueError: For an empty spec, an invalid name, unbalanced
            parentheses or text directly after a scope.
    """
    names: list[str] = []
    index, length = 0, len(text)
    expect = True  # A spec must follow: at the start or after a comma.
    while True:
        while index < length and text[index].isspace():
            index += 1
        if index == length:
            if expect and names:
                raise ValueError("tool grants must not end with an empty entry")
            if not names:
                raise ValueError("tool grants must not be empty strings")
            return names
        if text[index] == ",":
            if expect:
                raise ValueError("tool grants must not contain empty entries")
            expect = True
            index += 1
            continue
        match = _TOOL_NAME.match(text, index)
        if match is None:
            raise ValueError("tool grants must name tools")
        names.append(match.group())
        index = match.end()
        if index < length and text[index] == "(":
            depth = 0
            while index < length:
                depth += {"(": 1, ")": -1}.get(text[index], 0)
                index += 1
                if depth == 0:
                    break
            if depth:
                raise ValueError("tool grant scopes must close their parentheses")
        if index < length and not (text[index].isspace() or text[index] == ","):
            raise ValueError("tool grants must separate entries")
        expect = False


def _privileged(value: object) -> bool:
    """Return whether a tool grant names any tool beyond read-only ones.

    Args:
        value: ``tools`` or ``allowed-tools`` value: a comma or space
            separated string, or a YAML list of such strings.

    Returns:
        Whether any entry is privileged.

    Raises:
        ValueError: For a value that is not a string or list of strings, or
            any entry the tokenizer cannot consume completely.
    """
    if isinstance(value, str):
        items = [value]
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        items = value
    else:
        raise ValueError("tool grants must be a string or a list of strings")
    names = [name for item in items for name in _tool_specs(item)]
    return any(name.casefold() not in _READ_ONLY for name in names)


def _direct(item: dict[str, Any]) -> bool:
    """Return whether a sequence entry is a direct server definition.

    A direct definition sets a server field such as ``command`` to a scalar
    or list. An entry whose values are all mappings names inline servers,
    even when a name matches a field (``{type: {command: ...}}``).

    Args:
        item: Non-empty mapping from an ``mcpServers`` sequence.

    Returns:
        Whether ``item`` is one direct definition rather than named servers.

    Raises:
        ValueError: For an entry that mixes both shapes, so neither reading
            can hide a launcher.
    """
    if all(isinstance(field, dict) for field in item.values()):
        return False
    nested = [
        key
        for key, field in item.items()
        if isinstance(field, dict)
        and (key in _SERVER_KEYS or _SERVER_KEYS & field.keys())
    ]
    if nested or not _SERVER_KEYS & item.keys():
        raise ValueError("mcpServers entries must be one definition or named servers")
    return True


def _servers(value: object) -> list[Any]:
    """Return the inline MCP server definitions an ``mcpServers`` value holds.

    Agents accept a mapping of named servers or a sequence mixing server
    name references (strings), named inline servers (``{name: {...}}``) and
    direct definitions (``{command: ...}``). References add no command.

    Args:
        value: ``mcpServers`` value.

    Returns:
        Every definition, named and direct, in document order. Direct ones
        carry no name, so none can collide with or replace a named server.

    Raises:
        ValueError: For any entry that is not one of these shapes, an
            ambiguous entry, or a server name used twice.
    """
    items = value if isinstance(value, list) else None
    if isinstance(value, dict):
        servers = list(value.values())
    elif items is None:
        raise ValueError("mcpServers must be a mapping or a list")
    else:
        servers = []
        names: set[str] = set()
        for item in items:
            if isinstance(item, str) and item.strip():
                continue
            if not isinstance(item, dict) or not item:
                raise ValueError("mcpServers entries must be names or mappings")
            if _direct(item):
                servers.append(item)
                continue
            for name, server in item.items():
                if name in names:
                    raise ValueError(f"duplicate MCP server: {name!r}")
                names.add(name)
                servers.append(server)
    if not all(isinstance(server, dict) for server in servers):
        raise ValueError("MCP server definitions must be mappings")
    return servers


def _require(*, ok: bool, message: str) -> None:
    """Fail closed with ``ValueError``, which every frontmatter caller handles.

    Args:
        ok: Whether the checked shape is valid.
        message: Error message for an invalid shape.

    Raises:
        ValueError: When ``ok`` is false.
    """
    if not ok:
        raise ValueError(message)


def _hook(hook: Any) -> tuple[str, str]:
    """Validate one hook definition and return its type and target.

    Args:
        hook: One entry of a matcher group's ``hooks`` list.

    Returns:
        The hook type and its command, URL or prompt.

    Raises:
        ValueError: For a non-mapping, an unknown or missing type, a missing
            or empty target, or a ``command``/``url`` field on a hook type
            that does not use it, so no decoy can hide a launcher.
    """
    _require(ok=isinstance(hook, dict), message="hook definitions must be mappings")
    kind = hook.get("type")
    if not isinstance(kind, str) or kind not in _HOOK_FIELDS:
        raise ValueError(f"unsupported hook type: {kind!r}")
    field = _HOOK_FIELDS[kind]
    target = hook.get(field)
    if not isinstance(target, str) or not target.strip():
        raise ValueError(f"{kind} hooks require a nonempty string {field!r}")
    if any(key in hook for key in ("command", "url") if key != field):
        raise ValueError(f"{kind} hooks must not set another hook type's target")
    return kind, target


def _hooks(value: Any) -> dict[str, Any]:
    """Return the surface of a frontmatter ``hooks`` block, validating every entry.

    Each event maps to a list of matcher groups, and each group holds a
    ``hooks`` list of command, http, prompt or agent hooks. Every command
    hook contributes argv, every http hook an endpoint, and every event is
    recorded even when it runs no command.

    Args:
        value: ``hooks`` value.

    Returns:
        Surface fields as produced by ``extract_surface``.

    Raises:
        ValueError: For any shape outside that schema, including a
            non-mapping ``hooks`` value, or a literal secret.
    """
    _require(ok=isinstance(value, dict), message="hooks must be a mapping of events")
    normalized: dict[str, list[dict[str, Any]]] = {}
    endpoints: set[str] = set()
    for event, groups in value.items():
        _require(
            ok=isinstance(event, str) and bool(event.strip()),
            message="hook events must be nonempty strings",
        )
        _require(
            ok=isinstance(groups, list),
            message=f"hook event {event!r} must list matcher groups",
        )
        commands: list[dict[str, Any]] = []
        for group in groups:
            _require(
                ok=isinstance(group, dict) and isinstance(group.get("hooks"), list),
                message="hook matcher groups must hold a hooks list",
            )
            _require(
                ok=isinstance(group.get("matcher", ""), str),
                message="hook matchers must be strings",
            )
            for hook in group["hooks"]:
                kind, target = _hook(hook)
                if kind == "command":
                    commands.append(hook)
                elif kind == "http":
                    endpoints.add(target)
        normalized[event] = [{"hooks": commands}]
    found = extract_surface(role="lifecycle", data={"hooks": normalized})
    found["endpoints"] = sorted(endpoints)
    # Prompt, agent and http hooks may reference secrets too.
    found["secrets"] = secret_references(value)
    return found


def frontmatter_surface(metadata: dict[str, Any]) -> dict[str, Any] | None:
    """Return the execution surface a definition's frontmatter declares.

    Args:
        metadata: Mapping from ``parse_frontmatter``.

    Returns:
        ``None`` for instruction-only frontmatter. Otherwise an
        ``execSurface`` whose ``frontmatter`` entries record each gated key
        with its canonical JSON value, plus every hook and MCP server
        command, endpoint, event and secret reference.

    Raises:
        ValueError: For malformed tool grants, hooks or servers, non-JSON
            values or literal secrets in hooks or servers.
    """
    entries: list[str] = []
    commands: set[tuple[str, ...]] = set()
    sets: dict[str, set[str]] = {"endpoints": set(), "events": set(), "secrets": set()}
    for key, value in metadata.items():
        name = _normalize(key)
        if name not in _GATED and not (name in _TOOLS and _privileged(value)):
            continue
        try:
            encoded = json.dumps(value, sort_keys=True, separators=(",", ":"))
        except (TypeError, ValueError) as error:
            raise ValueError(f"frontmatter {key!r} must be plain data") from error
        entries.append(f"{key}={encoded}")
        if name == "mcpservers":
            # Malformed servers fail closed so a launcher cannot escape its pin check.
            servers = dict(enumerate(_servers(value)))
            found = extract_surface(role="integration", data={"mcpServers": servers})
        elif name == "hooks":
            # Malformed hooks fail closed so a decoy cannot drop a sibling launcher.
            found = _hooks(value)
        else:
            continue
        commands.update(tuple(argv) for argv in found["commands"])
        for item, values in sets.items():
            values.update(found[item])
    if not entries:
        return None
    argv = [list(command) for command in sorted(commands)]
    return {
        "commands": argv,
        **{item: sorted(values) for item, values in sets.items()},
        "launchers": launchers(argv),
        FRONTMATTER: sorted(entries),
    }


def document_surface(*, text: str, required: bool = True) -> dict[str, Any] | None:
    """Parse a skill or agent document and classify its frontmatter.

    Args:
        text: Full Markdown document.
        required: Whether frontmatter must be present.

    Returns:
        The execution surface, or ``None`` for an instruction-only document.
    """
    metadata = parse_frontmatter(text=text, required=required)
    return None if metadata is None else frontmatter_surface(metadata)
