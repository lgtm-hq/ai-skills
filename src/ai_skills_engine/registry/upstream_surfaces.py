"""Hooks and MCP servers a vendor plugin declares that no adapter delivers yet.

ADR 0012 section 1 delivers everything in a declared slice in its own role, with
executable surfaces denied by default under ADR 0011. Until the lifecycle and
integration adapters exist (lgtm-hq/ai-skills#383), the bake coverage report
lists each declared hook and MCP server as present upstream and not yet
deliverable, so nothing is dropped silently. Declarations are read as data;
nothing here runs vendor code.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum, auto
from pathlib import Path, PurePosixPath

from ai_skills_engine.registry.ingest_checks import read_bounded, safe_diagnostic
from ai_skills_engine.registry.plugin_bake import expand_skills_roots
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
# A parsed value no declaration can have, so callers report it as unreadable.
_UNREADABLE = "\x00unreadable"


class SurfaceKind(StrEnum):
    """What a vendor declaration would register on a host."""

    HOOK = auto()
    MCP_SERVER = auto()
    UNREADABLE = auto()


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
    SurfaceKind.UNREADABLE: (
        "declaration could not be read as JSON, so its hooks and MCP servers "
        "are not listed; nothing from it is delivered"
    ),
}


@dataclass(frozen=True, order=True)
class UpstreamSurface:
    """One undelivered hook or MCP server, as the coverage report names it.

    Attributes:
        path: Declaring file, relative to the vendor root.
        kind: Hook, MCP server or an unreadable declaration.
        name: Hook event or MCP server key; empty for an unreadable file.
        matcher: Hook tool matcher, when the declaration has one.
    """

    path: str
    kind: SurfaceKind
    name: str = ""
    matcher: str = ""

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
            ValueError: If keys or the kind are unknown.
        """
        if not isinstance(value, dict) or any(
            not isinstance(item, str) for item in value.values()
        ):
            msg = f"{label} must be an object of strings"
            raise TypeError(msg)
        if set(value) != {"path", "kind", "name", "matcher"}:
            msg = f"{label} must have exactly path, kind, name and matcher"
            raise ValueError(msg)
        if value["kind"] not in set(SurfaceKind):
            msg = f"{label} unknown kind: {value['kind']!r}"
            raise ValueError(msg)
        return cls(
            path=value["path"],
            kind=SurfaceKind(value["kind"]),
            name=value["name"],
            matcher=value["matcher"],
        )

    def render(self, *, vendor_id: str) -> str:
        """Render the coverage report bullet with its reason.

        Args:
            vendor_id: Owning vendor.

        Returns:
            One Markdown bullet.
        """
        subject = {
            SurfaceKind.HOOK: f"hook `{self.name}`",
            SurfaceKind.MCP_SERVER: f"MCP server `{self.name}`",
            SurfaceKind.UNREADABLE: "declaration",
        }[self.kind]
        if self.matcher:
            subject += f" (matcher `{self.matcher}`)"
        return safe_diagnostic(
            f"- `{vendor_id}`: {subject} in `{self.path}`: {_REASONS[self.kind]}"
        )


def find_upstream_surfaces(
    *, vendor: Vendor, vendor_root: Path
) -> tuple[UpstreamSurface, ...]:
    """List hooks and MCP servers declared by each plugin slice root.

    A slice root is the parent of each expanded ``skillsRoot``: the directory a
    Claude-format plugin keeps ``skills/`` in. Its host plugin manifests and
    default ``hooks/hooks.json`` and ``.mcp.json`` files are read as data.

    Args:
        vendor: Registry vendor with its plugin slices.
        vendor_root: Validated, materialized vendor tree.

    Returns:
        Sorted, de-duplicated surfaces.
    """
    surfaces: set[UpstreamSurface] = set()
    roots: set[Path] = set()
    for plugin in vendor.plugins:
        roots.update(
            path.parent
            for path in expand_skills_roots(
                vendor_root=vendor_root, pattern=plugin.skills_root
            )
        )
    for root in sorted(roots):
        surfaces.update(
            _root_surfaces(vendor=vendor, vendor_root=vendor_root, root=root)
        )
    return tuple(sorted(surfaces))


def _root_surfaces(
    *, vendor: Vendor, vendor_root: Path, root: Path
) -> Iterator[UpstreamSurface]:
    """Yield the surfaces one plugin root declares.

    Args:
        vendor: Registry vendor, for bounded reads.
        vendor_root: Materialized vendor tree.
        root: Plugin root inside it.

    Yields:
        Declared surfaces.
    """
    hook_files = {_DEFAULT_HOOKS}
    mcp_files = {_DEFAULT_MCP}
    for manifest in _PLUGIN_MANIFESTS:
        relative = _relative(vendor_root=vendor_root, path=root / manifest)
        data = _read_json(vendor=vendor, vendor_root=vendor_root, relative=relative)
        if data is None:
            continue
        if not isinstance(data, dict):
            yield UpstreamSurface(path=relative, kind=SurfaceKind.UNREADABLE)
            continue
        hooks = data.get("hooks")
        if isinstance(hooks, dict):
            yield from _hooks(path=relative, events=hooks)
        else:
            hook_files.update(_references(hooks))
        servers = data.get("mcpServers")
        if isinstance(servers, dict):
            yield from _servers(path=relative, servers=servers)
        else:
            mcp_files.update(_references(servers))
    for reference in sorted(hook_files):
        relative = _inside(vendor_root=vendor_root, root=root, reference=reference)
        data = _read_json(vendor=vendor, vendor_root=vendor_root, relative=relative)
        if data is None:
            continue
        events = data.get("hooks") if isinstance(data, dict) else None
        if not isinstance(events, dict):
            yield UpstreamSurface(path=relative, kind=SurfaceKind.UNREADABLE)
            continue
        yield from _hooks(path=relative, events=events)
    for reference in sorted(mcp_files):
        relative = _inside(vendor_root=vendor_root, root=root, reference=reference)
        data = _read_json(vendor=vendor, vendor_root=vendor_root, relative=relative)
        if data is None:
            continue
        if not isinstance(data, dict):
            yield UpstreamSurface(path=relative, kind=SurfaceKind.UNREADABLE)
            continue
        servers = data.get("mcpServers", data)
        if not isinstance(servers, dict):
            yield UpstreamSurface(path=relative, kind=SurfaceKind.UNREADABLE)
            continue
        yield from _servers(path=relative, servers=servers)


def _hooks(*, path: str, events: Mapping[str, object]) -> Iterator[UpstreamSurface]:
    """Yield one surface per event and matcher group.

    Args:
        path: Declaring file.
        events: Event name to matcher groups.

    Yields:
        Hook surfaces; a malformed event or group yields an unreadable one.
    """
    for event, groups in events.items():
        if not isinstance(groups, list):
            yield UpstreamSurface(path=path, kind=SurfaceKind.UNREADABLE)
            continue
        for group in groups:
            if not isinstance(group, dict):
                yield UpstreamSurface(path=path, kind=SurfaceKind.UNREADABLE)
                continue
            matcher = group.get("matcher")
            yield UpstreamSurface(
                path=path,
                kind=SurfaceKind.HOOK,
                name=str(event),
                matcher=matcher if isinstance(matcher, str) else "",
            )


def _servers(*, path: str, servers: Mapping[str, object]) -> Iterator[UpstreamSurface]:
    """Yield one surface per declared MCP server key.

    Args:
        path: Declaring file.
        servers: Server key to configuration.

    Yields:
        MCP server surfaces.
    """
    for name in servers:
        yield UpstreamSurface(path=path, kind=SurfaceKind.MCP_SERVER, name=str(name))


def _references(value: object) -> set[str]:
    """Collect declaration file paths a manifest field points to.

    Args:
        value: ``hooks`` or ``mcpServers`` value that is not inline.

    Returns:
        Referenced paths, relative to the plugin root.
    """
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {item for item in value if isinstance(item, str)}
    return set()


def _relative(*, vendor_root: Path, path: Path) -> str:
    """Return a vendor-root-relative POSIX path.

    Args:
        vendor_root: Materialized vendor tree.
        path: Path inside it.

    Returns:
        Relative path text.
    """
    return path.relative_to(vendor_root).as_posix()


def _inside(*, vendor_root: Path, root: Path, reference: str) -> str:
    """Resolve a plugin-relative reference without leaving the vendor tree.

    Args:
        vendor_root: Materialized vendor tree.
        root: Plugin root.
        reference: Declared path such as ``./hooks/hooks.json``.

    Returns:
        Vendor-root-relative path; an escaping reference is kept as written so
        the read finds nothing and the bake never follows it.
    """
    joined = PurePosixPath(_relative(vendor_root=vendor_root, path=root), reference)
    parts: list[str] = []
    for part in joined.parts:
        if part in {"", "."}:
            continue
        if part == ".." or PurePosixPath(part).is_absolute():
            return reference
        parts.append(part)
    return PurePosixPath(*parts).as_posix() if parts else reference


def _read_json(*, vendor: Vendor, vendor_root: Path, relative: str) -> object | None:
    """Read one declaration as bounded JSON data.

    Args:
        vendor: Registry vendor, for its ingest limits.
        vendor_root: Materialized vendor tree.
        relative: Vendor-root-relative path.

    Returns:
        Parsed JSON, ``None`` when the file is absent or outside the tree, or
        a non-JSON sentinel string when it cannot be parsed.
    """
    if PurePosixPath(relative).is_absolute() or ".." in PurePosixPath(relative).parts:
        return None
    path = vendor_root / relative
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data: object = json.loads(
            read_bounded(path=path, vendor=vendor.id, limits=vendor.ingest_limits)
        )
    except (UnicodeDecodeError, ValueError):
        return _UNREADABLE
    return data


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
        value: Parsed ``upstreamSurfaces`` value.
        fetched_vendors: Vendor ids that declared plugin slices.

    Returns:
        Vendor id to surfaces.

    Raises:
        TypeError: If the value or an entry has the wrong shape.
        ValueError: If a vendor was not fetched or an entry is malformed.
    """
    label = "BAKE.json upstreamSurfaces"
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
        parsed[vendor_id] = tuple(
            UpstreamSurface.from_json(item, label=f"{label}[{vendor_id!r}]")
            for item in items
        )
    return parsed
