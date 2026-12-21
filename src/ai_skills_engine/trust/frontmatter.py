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
from ai_skills_engine.trust.surface import extract_surface, launchers

FRONTMATTER = "frontmatter"
# Normalized spellings: case, whitespace, ``-`` and ``_`` are ignored.
_GATED = frozenset({"hooks", "mcpservers", "permissionmode"})
_TOOLS = frozenset({"tools", "allowedtools"})
# Tools that only read or ask. Every other name, including unknown names,
# wildcards, shell, file writes, subagents and MCP tools, is privileged.
_READ_ONLY = frozenset(
    {
        "read",
        "glob",
        "grep",
        "ls",
        "notebookread",
        "websearch",
        "webfetch",
        "todoread",
        "todowrite",
        "askuserquestion",
    }
)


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


def _privileged(value: object) -> bool:
    """Return whether a tool grant names any tool beyond read-only ones.

    Args:
        value: ``tools`` or ``allowed-tools`` value, a comma list or YAML list.

    Returns:
        Whether any entry is privileged.

    Raises:
        ValueError: For a value that is not a string or list of strings.
    """
    if isinstance(value, str):
        entries = re.split(r",(?![^()]*\))", value)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        entries = value
    else:
        raise ValueError("tool grants must be a string or a list of strings")
    names = (entry.split("(", 1)[0].strip().casefold() for entry in entries)
    return any(name and name not in _READ_ONLY for name in names)


def frontmatter_surface(metadata: dict[str, Any]) -> dict[str, Any] | None:
    """Return the execution surface a definition's frontmatter declares.

    Args:
        metadata: Mapping from ``parse_frontmatter``.

    Returns:
        ``None`` for instruction-only frontmatter. Otherwise an
        ``execSurface`` whose ``frontmatter`` entries record each gated key
        with its canonical JSON value; hook and MCP server commands are also
        extracted when they use the standalone configuration shape.

    Raises:
        ValueError: For malformed tool grants, non-JSON values or literal
            secrets in extracted hooks or servers.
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
        role = {"hooks": "lifecycle", "mcpservers": "integration"}.get(name)
        if role and isinstance(value, dict):
            field = "hooks" if role == "lifecycle" else "mcpServers"
            try:
                found = extract_surface(role=role, data={field: value})
            except (AttributeError, KeyError, TypeError):
                continue  # Nonstandard shapes stay gated by their entry alone.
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
