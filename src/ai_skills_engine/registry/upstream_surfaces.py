"""Hooks and MCP servers a vendor plugin declares that no adapter delivers yet.

ADR 0012 section 1 delivers everything in a declared slice in its own role, with
executable surfaces denied by default under ADR 0011. Until the lifecycle and
integration adapters exist (lgtm-hq/ai-skills#383), the bake coverage report
lists each declared hook and MCP server as present upstream and not yet
deliverable, so nothing is dropped silently.

Declarations are vendor data, read but never run. Hook events and server names
are accepted only as short identifiers; everything rendered is escaped. A
declaration that is too large, too deep, too long or malformed is listed as
unreadable with a fixed cause (ADR 0012 section 4) instead of failing the bake.
"""

from __future__ import annotations

import json
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path, PurePosixPath

from ai_skills_engine.registry.ingest_checks import read_bounded, safe_diagnostic
from ai_skills_engine.registry.plugin_bake import expand_skills_roots
from ai_skills_engine.registry.report_text import code_span
from ai_skills_engine.registry.vendor import Vendor

# Host plugin manifests may declare hooks and MCP servers inline or by path.
_PLUGIN_MANIFESTS = (
    ".claude-plugin/plugin.json",
    ".codex-plugin/plugin.json",
    ".cursor-plugin/plugin.json",
)
# Files a Claude-format plugin loads by default from its root.
_DEFAULT_HOOKS = "hooks/hooks.json"
_DEFAULT_MCP = ".mcp.json"
# Hook events and MCP server keys are identifiers, never prose.
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
_MAX_MATCHER = 200
_MAX_PATH = 512
# ``_load`` result for an absent file, distinct from a JSON ``null``.
_MISSING = object()
# Caps keep one hostile vendor from failing the whole bake (ADR 0012 sec. 4).
_MAX_DECLARATION_BYTES = 256 * 1024
_MAX_DEPTH = 64
_MAX_ENTRIES_PER_FILE = 128
_MAX_REFERENCES = 16
_MAX_SURFACES_PER_VENDOR = 512


class SurfaceKind(StrEnum):
    """What a vendor declaration would register on a host."""

    HOOK = auto()
    MCP_SERVER = auto()
    UNREADABLE = auto()


class Cause(StrEnum):
    """Why a declaration, or one entry in it, is listed as unreadable."""

    INVALID_JSON = "invalid-json"
    TOO_LARGE = "too-large"
    TOO_DEEP = "too-deep"
    TOO_MANY_ENTRIES = "too-many-entries"
    TOO_MANY_REFERENCES = "too-many-references"
    TOO_MANY_SURFACES = "too-many-surfaces"
    NOT_AN_OBJECT = "not-an-object"
    NO_HOOKS = "no-hooks"
    MALFORMED_ENTRY = "malformed-entry"
    INVALID_NAME = "invalid-name"
    INVALID_MATCHER = "invalid-matcher"
    MISSING_REFERENCE = "missing-reference"
    OUTSIDE_REFERENCE = "outside-reference"
    PATH_TOO_LONG = "path-too-long"
    INVALID_PATH = "invalid-path"
    NOT_A_FILE = "not-a-file"


_CAUSES = {
    Cause.INVALID_JSON: "the file is not valid JSON",
    Cause.TOO_LARGE: f"the file is larger than {_MAX_DECLARATION_BYTES} bytes",
    Cause.TOO_DEEP: f"the JSON nests deeper than {_MAX_DEPTH} levels",
    Cause.TOO_MANY_ENTRIES: (
        f"the file declares more than {_MAX_ENTRIES_PER_FILE} entries"
    ),
    Cause.TOO_MANY_REFERENCES: (
        f"a field references more than {_MAX_REFERENCES} declaration files"
    ),
    Cause.TOO_MANY_SURFACES: (
        f"the vendor declares more than {_MAX_SURFACES_PER_VENDOR} surfaces; "
        "the rest are not listed"
    ),
    Cause.NOT_AN_OBJECT: "the declaration is not a JSON object",
    Cause.NO_HOOKS: "the JSON has no hooks object",
    Cause.MALFORMED_ENTRY: "an entry has an unexpected shape",
    Cause.INVALID_NAME: (
        "a hook event or MCP server name is not an identifier "
        "(letters, digits, '.', '_' or '-', at most 64)"
    ),
    Cause.INVALID_MATCHER: (
        f"a hook matcher is not a string of at most {_MAX_MATCHER} characters "
        "that encodes as UTF-8"
    ),
    Cause.MISSING_REFERENCE: "a referenced declaration file is missing",
    Cause.PATH_TOO_LONG: (
        f"a declaration path is longer than {_MAX_PATH} characters, so it is "
        "not followed or named"
    ),
    Cause.INVALID_PATH: (
        "a declaration path does not encode as UTF-8, so it is not followed or named"
    ),
    Cause.OUTSIDE_REFERENCE: (
        "a declaration reference leaves the vendor tree and is not followed"
    ),
    Cause.NOT_A_FILE: "the declaration is not a regular file",
}

_REASONS = {
    SurfaceKind.HOOK: (
        "lifecycle role, present upstream, not yet deliverable: no adapter "
        "writes hook config and a mapped vendor cannot declare lifecycle "
        "capabilities (lgtm-hq/ai-skills#383)"
    ),
    SurfaceKind.MCP_SERVER: (
        "integration role, present upstream, not yet deliverable: no adapter "
        "writes MCP config and a mapped vendor cannot declare integration "
        "capabilities (lgtm-hq/ai-skills#383)"
    ),
}


@dataclass(frozen=True, order=True)
class UpstreamSurface:
    """One undelivered hook or MCP server, as the coverage report names it.

    Attributes:
        path: Declaring file, relative to the vendor root.
        kind: Hook, MCP server or an unreadable declaration or entry.
        name: Hook event or MCP server key; empty when unreadable.
        matcher: Hook tool matcher, when the declaration has one.
        cause: Why an unreadable surface was skipped; empty otherwise.
    """

    path: str
    kind: SurfaceKind
    name: str = ""
    matcher: str = ""
    cause: str = ""

    def to_json(self) -> dict[str, str]:
        """Serialize for ``BAKE.json`` coverage inputs.

        Returns:
            Plain JSON object with every field.
        """
        return {
            "path": self.path,
            "kind": str(self.kind),
            "name": self.name,
            "matcher": self.matcher,
            "cause": self.cause,
        }

    @classmethod
    def from_json(cls, value: object, *, label: str) -> UpstreamSurface:
        """Parse one recorded surface, failing closed on any other shape.

        Args:
            value: Parsed JSON value.
            label: Field name for error messages.

        Returns:
            The surface.

        Raises:
            TypeError: If the value is not an object of strings.
            ValueError: If keys, kind, name, matcher, cause or path are invalid.
        """
        if not isinstance(value, dict) or any(
            not isinstance(item, str) for item in value.values()
        ):
            msg = f"{label} must be an object of strings"
            raise TypeError(msg)
        if set(value) != {"path", "kind", "name", "matcher", "cause"}:
            msg = f"{label} must have exactly path, kind, name, matcher and cause"
            raise ValueError(msg)
        if value["kind"] not in set(SurfaceKind):
            msg = f"{label} unknown kind: {value['kind']!r}"
            raise ValueError(msg)
        surface = cls(
            path=value["path"],
            kind=SurfaceKind(value["kind"]),
            name=value["name"],
            matcher=value["matcher"],
            cause=value["cause"],
        )
        if not surface.valid():
            msg = f"{label} has an invalid path, name, matcher or cause"
            raise ValueError(msg)
        return surface

    def valid(self) -> bool:
        """Check the invariants detection guarantees.

        Returns:
            Whether every field is within its allowlist and caps.
        """
        if not valid_path(self.path):
            return False
        if self.kind is SurfaceKind.UNREADABLE:
            return (
                not self.name
                and not self.matcher
                and self.cause in {str(item) for item in Cause}
            )
        return (
            _IDENTIFIER.fullmatch(self.name) is not None
            and valid_matcher(self.matcher)
            and not self.cause
            and (self.kind is SurfaceKind.HOOK or not self.matcher)
        )

    def render(self, *, vendor_id: str) -> str:
        """Render the coverage report bullet with its reason, escaped.

        Args:
            vendor_id: Owning vendor.

        Returns:
            One Markdown bullet on a single line.
        """
        if self.kind is SurfaceKind.UNREADABLE:
            subject = "skipped"
            reason = _CAUSES[Cause(self.cause)]
        else:
            noun = "hook" if self.kind is SurfaceKind.HOOK else "MCP server"
            subject = f"{noun} {code_span(self.name)}"
            if self.matcher:
                subject += f" (matcher {code_span(self.matcher)})"
            reason = _REASONS[self.kind]
        return safe_diagnostic(
            f"- {code_span(vendor_id)}: {subject} in {code_span(self.path)}: {reason}"
        )


def _unreadable(path: str, cause: Cause) -> UpstreamSurface:
    """Build an unreadable surface.

    Args:
        path: Declaring file.
        cause: Fixed cause.

    Returns:
        The surface.
    """
    return UpstreamSurface(path=path, kind=SurfaceKind.UNREADABLE, cause=str(cause))


def _encodable(value: str) -> bool:
    """Check that a string can be written to UTF-8 ``BAKE.json``.

    A JSON escape of a lone surrogate (U+D800 to U+DFFF) or an undecodable
    file name (``surrogateescape``) leaves an unpaired surrogate, which UTF-8
    cannot encode.

    Args:
        value: Candidate string.

    Returns:
        Whether it holds no unpaired surrogate.
    """
    return not any(0xD800 <= ord(char) <= 0xDFFF for char in value)


def valid_path(path: str) -> bool:
    """Check a recorded declaration path; bake and ``--check`` share it.

    Args:
        path: Vendor-root-relative path.

    Returns:
        Whether it is non-empty, within the length cap and UTF-8 encodable.
    """
    return 0 < len(path) <= _MAX_PATH and _encodable(path)


def valid_matcher(matcher: object) -> bool:
    """Check a hook matcher; bake and ``--check`` share it.

    Args:
        matcher: Declared matcher.

    Returns:
        Whether it is a UTF-8 encodable string within the length cap.
    """
    return (
        isinstance(matcher, str)
        and len(matcher) <= _MAX_MATCHER
        and _encodable(matcher)
    )


def _checked(surface: UpstreamSurface) -> UpstreamSurface:
    """Keep a surface ``--check`` accepts, or replace it with one it does.

    Args:
        surface: Detected surface.

    Returns:
        The surface, or an unreadable entry for a path over the cap or one
        that does not encode as UTF-8.
    """
    if surface.valid():
        return surface
    if not _encodable(surface.path):
        return _unreadable(".", Cause.INVALID_PATH)
    if not valid_path(surface.path):
        return _unreadable(".", Cause.PATH_TOO_LONG)
    return _unreadable(surface.path, Cause.MALFORMED_ENTRY)


def find_upstream_surfaces(
    *, vendor: Vendor, vendor_root: Path
) -> tuple[UpstreamSurface, ...]:
    """List hooks and MCP servers declared by each plugin slice root.

    A slice's plugin root is the nearest directory, from the parent of its
    expanded ``skillsRoot`` up to the vendor root, holding a host plugin
    manifest; without one it is the parent of ``skillsRoot``. Its manifests and
    default ``hooks/hooks.json`` and ``.mcp.json`` are read as data.

    Args:
        vendor: Registry vendor with its plugin slices.
        vendor_root: Validated, materialized vendor tree.

    Returns:
        Sorted, de-duplicated surfaces, at most the per-vendor cap.
    """
    roots: set[Path] = set()
    for plugin in vendor.plugins:
        roots.update(
            _plugin_root(vendor_root=vendor_root, skills_root=path)
            for path in expand_skills_roots(
                vendor_root=vendor_root, pattern=plugin.skills_root
            )
        )
    surfaces: set[UpstreamSurface] = set()
    for root in sorted(roots):
        surfaces.update(
            _root_surfaces(
                vendor=vendor,
                vendor_root=vendor_root,
                root=root.relative_to(vendor_root).as_posix(),
            )
        )
    # Bake records only what --check accepts: both use UpstreamSurface.valid.
    ordered = sorted({_checked(item) for item in surfaces})
    if len(ordered) > _MAX_SURFACES_PER_VENDOR:
        ordered = [
            *ordered[: _MAX_SURFACES_PER_VENDOR - 1],
            _unreadable(".", Cause.TOO_MANY_SURFACES),
        ]
    return tuple(ordered)


def _plugin_root(*, vendor_root: Path, skills_root: Path) -> Path:
    """Find the plugin root that owns a skills root.

    Args:
        vendor_root: Materialized vendor tree.
        skills_root: Expanded ``skillsRoot`` inside it.

    Returns:
        Nearest ancestor with a host plugin manifest, else the parent.
    """
    for candidate in (
        skills_root.parent,
        *(
            parent
            for parent in skills_root.parent.parents
            if parent.is_relative_to(vendor_root)
        ),
    ):
        if any(
            (candidate / manifest).is_file() and not (candidate / manifest).is_symlink()
            for manifest in _PLUGIN_MANIFESTS
        ):
            return candidate
    return skills_root.parent


def _root_surfaces(
    *, vendor: Vendor, vendor_root: Path, root: str
) -> list[UpstreamSurface]:
    """Collect the surfaces one plugin root declares.

    Args:
        vendor: Registry vendor, for bounded reads.
        vendor_root: Materialized vendor tree.
        root: Plugin root, relative to the vendor root.

    Returns:
        Declared surfaces, including unreadable entries with their causes.
    """
    found: list[UpstreamSurface] = []
    hook_refs: list[tuple[str, str]] = []
    mcp_refs: list[tuple[str, str]] = []
    for manifest in _PLUGIN_MANIFESTS:
        path = posixpath.normpath(posixpath.join(root, manifest))
        data = _load(vendor=vendor, vendor_root=vendor_root, relative=path)
        if data is _MISSING:
            continue
        if isinstance(data, Cause):
            found.append(_unreadable(path, data))
            continue
        if not isinstance(data, dict):
            found.append(_unreadable(path, Cause.NOT_AN_OBJECT))
            continue
        entries: list[UpstreamSurface] = []
        entries.extend(
            _field(path=path, value=data.get("hooks"), refs=hook_refs, hooks=True)
        )
        entries.extend(
            _field(path=path, value=data.get("mcpServers"), refs=mcp_refs, hooks=False)
        )
        found.extend(_capped(path=path, entries=entries))
    for default, refs in ((_DEFAULT_HOOKS, hook_refs), (_DEFAULT_MCP, mcp_refs)):
        refs.append(("", default))
    for refs, hooks in ((hook_refs, True), (mcp_refs, False)):
        for declaring, reference in refs:
            found.extend(
                _referenced(
                    vendor=vendor,
                    vendor_root=vendor_root,
                    root=root,
                    declaring=declaring,
                    reference=reference,
                    hooks=hooks,
                )
            )
    return found


def _field(
    *, path: str, value: object, refs: list[tuple[str, str]], hooks: bool
) -> list[UpstreamSurface]:
    """Read a manifest ``hooks`` or ``mcpServers`` field: inline or by path.

    Args:
        path: Declaring manifest.
        value: Field value.
        refs: Collected ``(declaring file, reference)`` pairs, appended to.
        hooks: Whether this is the hooks field.

    Returns:
        Inline surfaces and unreadable entries.
    """
    if value is None:
        return []
    items = value if isinstance(value, list) else [value]
    found: list[UpstreamSurface] = []
    references = [item for item in items if isinstance(item, str)]
    if len(references) > _MAX_REFERENCES:
        found.append(_unreadable(path, Cause.TOO_MANY_REFERENCES))
    else:
        refs.extend((path, item) for item in references)
    for item in items:
        if isinstance(item, str):
            continue
        if not isinstance(item, dict):
            found.append(_unreadable(path, Cause.MALFORMED_ENTRY))
        elif hooks:
            # An inline object is the events mapping, or wraps it in "hooks".
            events = item.get("hooks", item)
            found.extend(
                _hooks(path=path, events=events)
                if isinstance(events, dict)
                else [_unreadable(path, Cause.MALFORMED_ENTRY)]
            )
        else:
            found.extend(_servers(path=path, data=item))
    return found


def _referenced(
    *,
    vendor: Vendor,
    vendor_root: Path,
    root: str,
    declaring: str,
    reference: str,
    hooks: bool,
) -> list[UpstreamSurface]:
    """Read one declaration file named by a manifest, or a default file.

    Args:
        vendor: Registry vendor, for bounded reads.
        vendor_root: Materialized vendor tree.
        root: Plugin root, relative to the vendor root.
        declaring: Manifest naming the file; empty for a default file.
        reference: Path relative to the plugin root.
        hooks: Whether this is a hooks file rather than an MCP file.

    Returns:
        Surfaces from the file, or one unreadable entry with its cause.
    """
    path = _resolve(root=root, reference=reference)
    if isinstance(path, Cause):
        return [_unreadable(declaring or root or ".", path)]
    data = _load(vendor=vendor, vendor_root=vendor_root, relative=path)
    if data is _MISSING:
        # A missing default file is normal; a missing named file is reported.
        return [_unreadable(path, Cause.MISSING_REFERENCE)] if declaring else []
    if isinstance(data, Cause):
        return [_unreadable(path, data)]
    if not isinstance(data, dict):
        return [_unreadable(path, Cause.NOT_AN_OBJECT)]
    if hooks:
        events = data.get("hooks")
        if not isinstance(events, dict):
            return [_unreadable(path, Cause.NO_HOOKS)]
        return _capped(path=path, entries=_hooks(path=path, events=events))
    return _capped(path=path, entries=_servers(path=path, data=data))


def _capped(*, path: str, entries: list[UpstreamSurface]) -> list[UpstreamSurface]:
    """Replace a file's entries with one unreadable entry when over the cap.

    Args:
        path: Declaring file.
        entries: Its surfaces.

    Returns:
        The entries, or a single too-many-entries surface.
    """
    if len(entries) > _MAX_ENTRIES_PER_FILE:
        return [_unreadable(path, Cause.TOO_MANY_ENTRIES)]
    return entries


def _hooks(*, path: str, events: Mapping[object, object]) -> list[UpstreamSurface]:
    """List one surface per event and matcher group.

    Args:
        path: Declaring file.
        events: Event name to matcher groups.

    Returns:
        Hook surfaces; malformed events, groups, names or matchers are
        unreadable entries.
    """
    if len(events) > _MAX_ENTRIES_PER_FILE:
        return [_unreadable(path, Cause.TOO_MANY_ENTRIES)]
    found: list[UpstreamSurface] = []
    for event, groups in events.items():
        if not isinstance(event, str) or not _IDENTIFIER.fullmatch(event):
            found.append(_unreadable(path, Cause.INVALID_NAME))
            continue
        if not isinstance(groups, list):
            found.append(_unreadable(path, Cause.MALFORMED_ENTRY))
            continue
        if len(groups) > _MAX_ENTRIES_PER_FILE:
            return [_unreadable(path, Cause.TOO_MANY_ENTRIES)]
        for group in groups:
            if not isinstance(group, dict):
                found.append(_unreadable(path, Cause.MALFORMED_ENTRY))
                continue
            matcher = group.get("matcher", "")
            if not valid_matcher(matcher):
                found.append(_unreadable(path, Cause.INVALID_MATCHER))
                continue
            found.append(
                UpstreamSurface(
                    path=path, kind=SurfaceKind.HOOK, name=event, matcher=matcher
                )
            )
    return found


def _servers(*, path: str, data: Mapping[object, object]) -> list[UpstreamSurface]:
    """List one surface per MCP server key.

    Args:
        path: Declaring file.
        data: An ``mcpServers`` wrapper or a flat server mapping. Keys that
            start with ``$`` (such as ``$schema``) are metadata, not servers.

    Returns:
        MCP server surfaces; invalid names are unreadable entries.
    """
    servers = data.get("mcpServers", data)
    if not isinstance(servers, dict):
        return [_unreadable(path, Cause.MALFORMED_ENTRY)]
    if len(servers) > _MAX_ENTRIES_PER_FILE:
        return [_unreadable(path, Cause.TOO_MANY_ENTRIES)]
    found: list[UpstreamSurface] = []
    for name, config in servers.items():
        if isinstance(name, str) and name.startswith("$"):
            continue
        if not isinstance(name, str) or not _IDENTIFIER.fullmatch(name):
            found.append(_unreadable(path, Cause.INVALID_NAME))
        elif not isinstance(config, dict):
            found.append(_unreadable(path, Cause.MALFORMED_ENTRY))
        else:
            found.append(
                UpstreamSurface(path=path, kind=SurfaceKind.MCP_SERVER, name=name)
            )
    return found


def _resolve(*, root: str, reference: str) -> str | Cause:
    """Resolve a plugin-relative reference inside the vendor tree.

    Args:
        root: Plugin root, relative to the vendor root.
        reference: Declared path such as ``./hooks/hooks.json``.

    Returns:
        Normalized vendor-root-relative path; ``PATH_TOO_LONG`` when the
        reference or the joined path is over the cap; ``INVALID_PATH`` when
        it does not encode as UTF-8; ``OUTSIDE_REFERENCE`` when it is
        absolute or leaves the vendor tree.
    """
    if len(reference) > _MAX_PATH:
        return Cause.PATH_TOO_LONG
    if not _encodable(reference):
        return Cause.INVALID_PATH
    if (
        not reference
        or "\x00" in reference
        or "\\" in reference
        or PurePosixPath(reference).is_absolute()
    ):
        return Cause.OUTSIDE_REFERENCE
    path = posixpath.normpath(posixpath.join(root, reference))
    if path in {".", ".."} or path.startswith("../"):
        return Cause.OUTSIDE_REFERENCE
    return path if valid_path(path) else Cause.PATH_TOO_LONG


def _load(*, vendor: Vendor, vendor_root: Path, relative: str) -> object:
    """Read one declaration as bounded JSON data.

    Args:
        vendor: Registry vendor, for its ingest limits.
        vendor_root: Materialized vendor tree.
        relative: Normalized vendor-root-relative path.

    Returns:
        Parsed JSON, including ``None`` for a JSON ``null``; ``_MISSING`` when
        the file is absent; a :class:`Cause` when it cannot be read within
        the caps.
    """
    path = vendor_root / relative
    if not path.exists() and not path.is_symlink():
        return _MISSING
    if path.is_symlink() or not path.is_file():
        return Cause.NOT_A_FILE
    if path.stat().st_size > _MAX_DECLARATION_BYTES:
        return Cause.TOO_LARGE
    try:
        raw = read_bounded(path=path, vendor=vendor.id, limits=vendor.ingest_limits)
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return Cause.INVALID_JSON
    except (OSError, ValueError):
        return Cause.NOT_A_FILE
    if _depth(text) > _MAX_DEPTH:
        return Cause.TOO_DEEP
    try:
        data: object = json.loads(text)
    except RecursionError:
        return Cause.TOO_DEEP
    except ValueError:
        return Cause.INVALID_JSON
    return data


def _depth(text: str) -> int:
    """Measure JSON container nesting without recursion.

    Args:
        text: Candidate JSON text.

    Returns:
        Deepest ``[``/``{`` nesting outside strings.
    """
    depth = deepest = 0
    in_string = escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif char in "]}":
            depth -= 1
    return deepest


def render_upstream_surfaces(
    *, surfaces: Mapping[str, tuple[UpstreamSurface, ...]]
) -> list[str]:
    """Render the coverage report section for undelivered surfaces.

    Args:
        surfaces: Vendor id to its undelivered surfaces.

    Returns:
        Markdown lines, starting with a blank separator.
    """
    lines = [
        "",
        "## Not yet deliverable",
        "",
        "Hooks and MCP servers that vendor plugins declare. ADR 0012 delivers",
        "them in their own role, denied by default under ADR 0011.",
        "",
    ]
    bullets = [
        surface.render(vendor_id=vendor_id)
        for vendor_id, items in sorted(surfaces.items())
        for surface in items
    ]
    lines.extend(bullets or ["None."])
    return lines


def surfaces_to_json(
    *, surfaces: Mapping[str, tuple[UpstreamSurface, ...]]
) -> dict[str, list[dict[str, str]]]:
    """Serialize surfaces for ``BAKE.json`` coverage inputs.

    Args:
        surfaces: Vendor id to its undelivered surfaces.

    Returns:
        JSON object keyed by vendor id.
    """
    return {
        vendor_id: [item.to_json() for item in items]
        for vendor_id, items in sorted(surfaces.items())
    }


def surfaces_from_json(
    *, value: object, fetched_vendors: frozenset[str]
) -> dict[str, tuple[UpstreamSurface, ...]]:
    """Parse recorded surfaces that ``--check`` cannot re-derive offline.

    Args:
        value: Parsed ``upstreamSurfaces`` value; ``None`` when absent.
        fetched_vendors: Vendor ids that declared plugin slices.

    Returns:
        Vendor id to surfaces.

    Raises:
        TypeError: If the value or an entry has the wrong shape.
        ValueError: If the field is missing, a vendor was not fetched, an
            entry is malformed, or a vendor exceeds the per-vendor cap.
    """
    label = "BAKE.json coverageInputs.upstreamSurfaces"
    if value is None:
        msg = f"{label} is missing; rerun scripts/bake_vendor_plugins.py"
        raise ValueError(msg)
    if not isinstance(value, dict):
        msg = f"{label} must be a mapping"
        raise TypeError(msg)
    parsed: dict[str, tuple[UpstreamSurface, ...]] = {}
    for vendor_id, items in value.items():
        if vendor_id not in fetched_vendors:
            msg = f"{label} unexpected vendor: {vendor_id!r}"
            raise ValueError(msg)
        if not isinstance(items, list):
            msg = f"{label}[{vendor_id!r}] must be a list"
            raise TypeError(msg)
        if len(items) > _MAX_SURFACES_PER_VENDOR:
            msg = f"{label}[{vendor_id!r}] exceeds {_MAX_SURFACES_PER_VENDOR} entries"
            raise ValueError(msg)
        parsed[vendor_id] = tuple(
            UpstreamSurface.from_json(item, label=f"{label}[{vendor_id!r}]")
            for item in items
        )
    return parsed
