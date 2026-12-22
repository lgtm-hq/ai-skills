"""Surgical configuration edits. Never serialize a host's entire document."""

import hashlib
import json
import re
from typing import Any

import tomlkit
from tomlkit.exceptions import TOMLKitError

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.strict_json import load_object


def fingerprint(value: object) -> str:
    """Hash a key value independently of surrounding layout and ordering."""
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return "sha256:" + hashlib.sha256(data.encode()).hexdigest()


def parse(text: str, *, toml: bool) -> dict[str, Any]:
    """Fail closed on ambiguous JSON and non-lossless TOML."""
    if not toml:
        return load_object(text.encode(), source="host config")
    try:
        doc = tomlkit.parse(text)
        if doc.as_string() != text:
            raise InstallError("TOML round trip changed foreign bytes")
        return dict(doc.unwrap())
    except TOMLKitError as error:
        raise InstallError("invalid host TOML") from error


def _skip(text: str, start: int) -> int:
    """Locate a token after valid JSON whitespace."""
    while start < len(text) and text[start] in " \t\r\n":
        start += 1
    return start


def _members(text: str, start: int) -> list[tuple[str, int, int, int]]:
    """Locate exact member and value spans in a previously validated container."""
    decoder = json.JSONDecoder()
    pos = _skip(text, start + 1)
    result = []
    while text[pos] not in "]}":
        begin = pos
        if text[start] == "{":
            name, pos = decoder.raw_decode(text, pos)
            pos = _skip(text, _skip(text, pos) + 1)
            value, end = decoder.raw_decode(text, pos)
        else:
            value, end = decoder.raw_decode(text, pos)
            name = fingerprint(value)
        result.append((name, begin, pos, end))
        pos = _skip(text, end)
        if text[pos] == ",":
            pos = _skip(text, pos + 1)
    return result


def _wrap(key: str, value: str, array: bool) -> str:
    """Encode a single new member."""
    return value if array else json.dumps(key) + ":" + value


def splice(
    text: str, path: list[str], value: object, *, hook: bool = False, position: int = 0
) -> str:
    """Add or remove exactly one named key or fingerprinted array entry.

    Args:
        text: Validated JSON.
        path: Object keys ending in the fingerprint for a hook.
        value: New value, or None to remove.
        hook: The final container is an array.
        position: Original sibling index when restoring a deleted member.

    Returns:
        Edited JSON retaining the original foreign tokens.

    Raises:
        InstallError: For an ambiguous entry or unexpected structure.
    """
    start = _skip(text, 0)
    for i, key in enumerate(path):
        last = i == len(path) - 1
        array = hook and last
        if text[start] != ("[" if array else "{"):
            raise InstallError("unexpected host config container")
        members = _members(text, start)
        matches = [n for n, item in enumerate(members) if item[0] == key]
        if not matches and value is not None:
            part = json.dumps(value, separators=(",", ":"))
            for j in reversed(range(i + 1, len(path))):
                part = (
                    "[" + part + "]"
                    if hook and j == len(path) - 1
                    else "{" + _wrap(path[j], part, False) + "}"
                )
            addition = _wrap(key, part, array)
            if last and members and position > 0:
                offset = members[min(position, len(members)) - 1][3]
                return text[:offset] + "," + addition + text[offset:]
            addition += "," if members else ""
            return text[: start + 1] + addition + text[start + 1 :]
        if len(matches) != 1:
            raise InstallError("missing or duplicate host config entry")
        n = matches[0]
        _, begin, start, end = members[n]
        if last:
            if value is not None:
                return (
                    text[:start] + json.dumps(value, separators=(",", ":")) + text[end:]
                )
            if n + 1 < len(members):
                end = _skip(text, end) + 1
            elif n:
                begin = _skip(text, members[n - 1][3])
            return text[:begin] + text[end:]
    raise InstallError("empty config path")


def table(key: str, value: dict[str, Any]) -> str:
    """Render a single self-contained Codex table, independent of foreign bytes."""
    doc = tomlkit.document()
    doc["mcp_servers"] = {key: value}
    return doc.as_string()


type Neighbours = dict[str, list[str] | None]


def _headers(text: str) -> list[tuple[list[str], int]]:
    """Locate physical table boundaries, including quoted names and array tables."""
    headers: list[tuple[list[str], int]] = []
    start = 0
    for match in re.finditer(r"(?m)^[ \t]*\[.*$", text):
        try:
            node: Any = tomlkit.parse(match.group() + "\n").unwrap()
            # A header-shaped line inside a string or array has an incomplete
            # preceding section. Never splice into such a value.
            tomlkit.parse(text[start : match.start()])
        except TOMLKitError:
            continue
        path = []
        while node:
            if isinstance(node, list):
                node = node[0]
            else:
                name, node = next(iter(node.items()))
                path.append(name)
        start = match.start()
        headers.append((path, start))
    return headers


def _restore_offset(text: str, neighbours: Neighbours) -> int:
    """Prefer the preceding table, then the following one, then EOF."""
    headers = _headers(text)
    following = len(headers)
    for index, (path, _) in enumerate(headers):
        if path == neighbours.get("previous"):
            following = index + 1
            # For an array of tables, use the last matching predecessor.
            continue
        if path == neighbours.get("next") and following == len(headers):
            following = index
    if following == len(headers):
        return len(text)
    offset = headers[following][1]
    # The leading newline belongs to the next managed block, even when
    # the original user file lacked a terminal newline.
    if offset and text.startswith("[mcp_servers.", offset):
        offset -= 1
    return offset


def edit_table(
    text: str,
    key: str,
    before: dict[str, Any] | None,
    after: dict[str, Any] | None,
    position: Neighbours | None = None,
) -> tuple[str, Neighbours | None]:
    """Splice only the canonical table we emitted, then reparse the whole file.

    A match in a string, duplicate match or edited table layout fails closed.
    """
    expected = parse(text, toml=True)
    servers = expected.setdefault("mcp_servers", {})
    previous = None
    if before is not None:
        block = "\n" + table(key, before)
        if text.count(block) != 1:
            raise InstallError(f"config drift: cannot safely remove TOML table {key}")
        offset = text.index(block)
        headers = _headers(text)
        index = headers.index((["mcp_servers", key], offset + 1))
        end = offset + len(block)
        previous = {
            "previous": headers[index - 1][0] if index else None,
            "next": next((path for path, pos in headers if pos >= end), None),
        }
        text = text.replace(block, "", 1)
        del servers[key]
    if after is not None:
        if before is None:
            offset = _restore_offset(text, position) if position else len(text)
        block = "\n" + table(key, after)
        text = text[:offset] + block + text[offset:]
        servers[key] = after
    actual = parse(text, toml=True)
    if not servers and "mcp_servers" not in actual:
        del expected["mcp_servers"]
    if actual != expected:
        raise InstallError("TOML edit changed foreign keys")
    return text, previous
