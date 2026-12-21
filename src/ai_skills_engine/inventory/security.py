"""Static reverse dependencies for accidental vendor security exclusions."""

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path, PurePosixPath

from ai_skills_engine.artifacts.references import destinations, markdown_body
from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.inventory.package_id import PackageId
from ai_skills_engine.inventory.payload import source_path
from ai_skills_engine.inventory.projection import project_package
from ai_skills_engine.manifest.identity import matches
from ai_skills_engine.manifest.package import Package
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.registry.ingest_checks import read_bounded
from ai_skills_engine.registry.ingest_limits import DEFAULT_LIMITS
from ai_skills_engine.registry.safe_tree import walk_files
from ai_skills_engine.trust.frontmatter import parse_frontmatter

type Declarations = tuple[tuple[Package, dict[str, str]], ...]
type Index = dict[str, set[str]]

_SCRIPT = re.compile(
    r"(?<![\w./-])([\w./-]+\.(?:py|sh|bash|js|mjs|cjs|ts|rb|pl|ps1|zsh|fish)"
    r"|[\w./-]+/SKILL\.md|(?:[\w./-]+/)?scripts/[\w./-]+)\b"
)
_CALL = re.compile(
    r"(?i)(?:\b(?:skill|agent|specialist)[:/(]|\b(?:call|invoke|run|use)s?\s+"
    r"(?:(?:the\s+)?(?:skill|agent)\s+)?|(?<![\w./])[/@])[`'\" ]*([\w.-]+)"
)
_OPAQUE = re.compile(
    r"(?i)\b(?:calls?|invokes?|runs?|uses?|skill|agent|scripts?|python3?|bash|node)"
    r"(?:[:/ ]+)[^`\n]{0,80}(?:\$|\{\{|<[^>]+>|\bdynamically\b)"
    r"|\b(?:opaque|dynamic|prose-only)[ -](?:reference|dependency|call)\b"
    r"|\b(?:call|invoke|run)s?\s+(?:the|an)\s+(?!skill|agent)"
    r"|\b(?:call|invoke|run|skill|agent)s?[:( ][`'\" ]*(?:\$|\{|<)"
    r"|(?:scripts/|\b(?:python3?|bash|node)\s+)[^\s]*(?:\$|\{|\*)"
    r"|\b(?:eval|exec|import_module)\s*\("
    r"|\b(?:calls?|invokes?|runs?|uses?)\s+[`'\"]?(?:\[|/[$<{])"
)


def _references(text: str, file: str, paths: Index, names: Index) -> Iterator[str]:
    """Resolve static calls without executing or interpolating vendor text.

    Args:
        text: UTF-8 payload.
        file: Source path.
        paths: Delivered files and directories to owners.
        names: Capability names, aliases and script basenames to owners.

    Yields:
        Referenced item paths.

    Raises:
        TypeError: For a malformed frontmatter reference list.
        ValueError: For opaque, ambiguous or missing references.
    """
    error = f"Cannot resolve security dependencies in {file!r}"
    if file.lower().endswith((".md", ".markdown", ".mdc")):
        metadata = parse_frontmatter(text=text, required=False) or {}
        for key in ("skills", "agents"):
            references = metadata.get(key, [])
            if not isinstance(references, list):
                raise TypeError(error)
            for name in references:
                if not isinstance(name, str) or len(names.get(name, ())) != 1:
                    raise ValueError(error)
                yield from names[name]
        prefix, body = markdown_body(text)
        links, _ = destinations(body)
        start = 0
        parts = [prefix]
        for link in links:
            parts.extend((body[start : link.start], " "))
            start = link.end
        text = "".join((*parts, body[start:]))
    if _OPAQUE.search(text):
        raise ValueError(error)
    for match in _SCRIPT.finditer(text):
        target = match[1]
        local = posixpath.normpath(posixpath.join(posixpath.dirname(file), target))
        candidates = {local, posixpath.normpath(target.lstrip("/"))} & paths.keys()
        if len(candidates) == 1:
            yield from paths[candidates.pop()]
        elif not candidates and "/" not in target and len(names.get(target, ())) == 1:
            yield from names[target]
        else:
            raise ValueError(error)
    for match in _CALL.finditer(text):
        name = match[1].rstrip(".")
        if (
            (name in {"python", "python3", "bash", "sh", "node"} and name not in names)
            or _SCRIPT.fullmatch(name)
            or text.startswith("/", match.end())
        ):
            continue
        if name in names:
            if len(names[name]) != 1:
                raise ValueError(error)
            yield from names[name]
        elif not re.match(r"(?i)uses? (?!skill |agent )", match[0]):
            raise ValueError(error)


def _graph(
    vendor: Vendor, publisher: str, declarations: Declarations, root: Path
) -> tuple[Index, Index]:
    """Index all item paths and file owners at the original pin.

    Args:
        vendor: Import policy.
        publisher: Qualified identity prefix.
        declarations: Unfiltered slices.
        root: Pinned tree.

    Returns:
        Reverse edges and unique delivered files with their owners.

    Raises:
        ValueError: For a broken dependency or unreadable payload.
    """
    reverse: Index = defaultdict(set)
    files: Index = defaultdict(set)
    names: Index = defaultdict(set)
    capabilities: dict[str, str] = {}
    resources: dict[str, str] = {}
    packages = []
    for package, aliases in declarations:
        key = PackageId(publisher=publisher, name=package.id)
        projected = project_package(package=package, package_id=key)
        packages.append(projected)
        for cap in projected.capabilities:
            identity = f"{key}:{cap.role}/{cap.id}"
            if identity in capabilities:
                raise ValueError(f"Ambiguous security dependency {identity!r}")
            capabilities[identity] = cap.path
            stem = PurePosixPath(cap.path).stem
            for name in (cap.id, stem, aliases.get(stem, stem)):
                names[name].add(cap.path)
        for resource in projected.resources:
            identity = f"{key}:resource/{resource.id}"
            if identity in resources:
                raise ValueError(f"Ambiguous security dependency {identity!r}")
            resources[identity] = resource.path
    for package in packages:
        for cap in package.capabilities:
            for selectors, identities in (
                (cap.requires, capabilities),
                (cap.resources, resources),
            ):
                for selector in selectors:
                    targets = {
                        path
                        for identity, path in identities.items()
                        if matches(selector=selector, identity=identity)
                    }
                    if not targets:
                        raise ValueError(f"Unresolved security dependency {selector!r}")
                    for target in targets:
                        reverse[target].add(cap.path)
    for path in sorted(set(capabilities.values()) | set(resources.values())):
        if path != PurePosixPath(path).as_posix():
            raise ValueError(f"Noncanonical security item path: {path!r}")
        source = source_path(root=root, relative=path)
        reverse.setdefault(path, set())
        for member in walk_files(root=source) if source.is_dir() else (source,):
            relative = member.relative_to(root).as_posix()
            if member.stat().st_nlink > 1:
                raise ValueError(f"Ambiguous security file alias: {relative}")
            files[relative].add(path)
            names[member.name].add(path)
    for file, owners in sorted(files.items()):
        for owner in owners:
            reverse[owner].update(owners)
        data = read_bounded(
            path=root / file,
            vendor=vendor.id,
            limits=vendor.ingest_limits or DEFAULT_LIMITS,
        )
        if b"\x00" in data:
            raise ValueError(f"Opaque security payload: {file}")
        for dependency in _references(data.decode("utf-8"), file, files, names):
            reverse[dependency].update(owners)
    return reverse, files


def security_closures(
    *, vendor: Vendor, publisher: str, declarations: Declarations, root: Path
) -> tuple[ExcludedItem, ...]:
    """Compute each closure independently and enforce the union threshold.

    Args:
        vendor: Import and security policy.
        publisher: Vendor identity prefix.
        declarations: Original packages.
        root: Pinned source tree.

    Returns:
        One report row per cause and affected item.

    Raises:
        ValueError: For unresolved items or mandatory retirement.
    """
    reverse, files = _graph(vendor, publisher, declarations, root)
    removed: set[str] = set()
    rows: list[ExcludedItem] = []
    for rule in vendor.exclude_paths:
        if rule.category != "security":
            continue
        pending = {rule.path} if rule.path in reverse else set(files.get(rule.path, ()))
        if not pending:
            raise ValueError(f"Unknown security exclusion: {rule.path!r}")
        closure: set[str] = set()
        while pending:
            path = pending.pop()
            closure.add(path)
            pending.update(reverse[path] - closure)
        removed.update(closure)
        rows.extend(
            ExcludedItem(vendor.id, path, rule.path, rule.reason, "security")
            for path in closure
        )
    count = sum(bool(owners & removed) for owners in files.values())
    if 2 * len(removed) > len(reverse) or 2 * count > len(files):
        raise ValueError(
            f"Retire vendor {vendor.id} in retiredVendors: closure exceeds 50% "
            f"({len(removed)}/{len(reverse)} items, {count}/{len(files)} files)"
        )
    return tuple(sorted(rows))


def secure_package(package: Package, removed: set[str]) -> Package:
    """Remove unsafe items, projection bindings and now-unused projected files.

    Args:
        package: Original declaration.
        removed: Union of security closures.

    Returns:
        Package safe to pass to ordinary preference filtering.
    """
    kept = tuple(cap for cap in package.capabilities if cap.path not in removed)
    projection = package.artifact_resources
    if projection:
        bindings = {f"{cap.role}/{cap.id}" for cap in kept}
        bound = {
            key: ids for key, ids in projection.bindings.items() if key in bindings
        }
        used = {name for ids in bound.values() for name in ids}
        projection = (
            replace(
                projection,
                bindings=bound,
                resources=tuple(r for r in projection.resources if r.id in used),
            )
            if bound
            else None
        )
    return replace(
        package,
        capabilities=kept,
        resources=tuple(r for r in package.resources if r.path not in removed),
        artifact_resources=projection,
    )
