"""Static reverse dependencies for accidental vendor security exclusions."""

import posixpath
import re
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import replace
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from ai_skills_engine.artifacts.references import destinations, markdown_body
from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.inventory.package_id import PackageId
from ai_skills_engine.inventory.payload import source_path
from ai_skills_engine.inventory.projection import project_package
from ai_skills_engine.manifest.identity import matches
from ai_skills_engine.manifest.migrations import migrate
from ai_skills_engine.manifest.package import Package
from ai_skills_engine.manifest.vendor import Vendor
from ai_skills_engine.registry.ingest_checks import read_bounded
from ai_skills_engine.registry.ingest_limits import DEFAULT_LIMITS
from ai_skills_engine.registry.safe_tree import walk_files
from ai_skills_engine.selection.closure import closure as dependency_closure
from ai_skills_engine.selection.scope import SelectionScope
from ai_skills_engine.selection.selectors import resolve_selectors

type Declarations = tuple[tuple[Package, dict[str, str]], ...]
type Index = dict[str, set[str]]

_MODULE = re.compile(
    r"""(?:\b(?:from|source|require|import_module|__import__|run_module)"""
    r"""\b\s*\(?\s*(?:(?:name|mod_name)\s*=\s*)?['"]?"""
    r"""|(?<!\w)-m(?:['"]?[,\s]+['"]?)?)([\w./-]+)"""
)
_IMPORT = re.compile(r"(?:\bfrom\s+([\w.]+)\s+)?\bimport\b\s*\(?")
_IMPORT_NAME = re.compile(
    r"""(?:\s|\\\r?\n|#[^\n]*\n)*['"]?([\w./-]+)(?:\s+as\s+\w+)?\s*(,?)"""
)
_TOKEN = re.compile(r"[\w./-]+")
_CALL = re.compile(
    r"(?:\b(?:uses?|calls?|invokes?|runs?|loads?|requires?|spawns?|delegates?\s+to)"
    r"\s+(?:the\s+)?|\b(?:skill|agent)(?:\s*[:(=]\s*|\s+)"
    r"|\bskill\s+tool\s+with\s+|(?:/|\bskill\()[\w.-]+:|`)[\[(]*$",
    re.IGNORECASE,
)
_MARKERS = ('"', "'", "**")
_ROLE = re.compile(r"\s+(?:skill|agent)\b", re.IGNORECASE)
_FRONTMATTER_REFS = re.compile(
    r"^(?:skills?|agents?|requires|resources|dependencies):([^\n]*(?:\n[ \t-][^\n]*)*)",
    re.MULTILINE | re.IGNORECASE,
)
_SCRIPT_SUFFIXES = {
    ".py",
    ".sh",
    ".bash",
    ".js",
    ".mjs",
    ".cjs",
    ".ts",
    ".rb",
    ".pl",
    ".ps1",
    ".zsh",
    ".fish",
}
_DOCUMENT_SUFFIXES = {".md", ".markdown", ".mdc"}


def _tokens(text: str, file: str) -> Iterator[str]:
    """Keep local Markdown destinations, including escaped paths and HTML.

    Args:
        text: Decoded payload, including frontmatter.
        file: Source coordinate.

    Yields:
        Literal destinations and path, module or name tokens in the full text.
    """
    suffix = posixpath.splitext(file)[1].lower()
    if suffix in _DOCUMENT_SUFFIXES:
        frontmatter, body = markdown_body(text)
        for field in _FRONTMATTER_REFS.finditer(frontmatter):
            yield from _TOKEN.findall(field[1])
        links, unmatched = destinations(body)
        for value in (*[link.value for link in links], *unmatched):
            yield unquote(value.split("#", 1)[0].split("?", 1)[0])
    # Shell variables can stand for either the plugin or the skill directory.
    decoded = re.sub(r"\$\w+(?=/)", "", unquote(text))
    for match in _TOKEN.finditer(decoded):
        token = match[0].rstrip(".")
        if (
            suffix in _SCRIPT_SUFFIXES
            or "/" in token
            or "." in token
            or _CALL.search(decoded, max(0, match.start() - 64), match.start())
            or _ROLE.match(decoded, match.end())
            or any(
                decoded.endswith(marker, 0, match.start())
                and decoded.startswith(marker, match.end())
                for marker in _MARKERS
            )
        ):
            yield token


def _path_targets(token: str, bases: set[str], paths: Index, depth: int) -> set[str]:
    """Collect all possible owners even when a local path shadows a root file.

    Args:
        token: Literal path, possibly prefixed by an installation directory.
        bases: Containing file directory and item roots.
        paths: Indexed vendor paths.
        depth: Maximum indexed path depth, bounding the suffix search.

    Returns:
        Union of matching file, item and repository relative owners.
    """
    targets: set[str] = set()
    relative = token.lstrip("/")
    if not token.startswith("/") or relative.startswith("../"):
        for base in bases:
            local = posixpath.normpath(posixpath.join(base, relative))
            targets.update(paths.get(local, ()))
    parts = posixpath.normpath(relative).rsplit("/", depth)
    for size in range(1, min(depth, len(parts)) + 1):
        targets.update(paths.get("/".join(parts[-size:]), ()))
    return targets


def _module_targets(
    token: str, modules: Index, directory: str, depth: int
) -> Iterator[set[str]]:
    """Resolve a module and the packages initialized by its import.

    Args:
        token: Possible literal import name.
        modules: Indexed module names and script stems.
        directory: Dotted directory of the importing script.
        depth: Maximum indexed path depth, bounding the package search.

    Yields:
        Candidate owners for each dependency separately.
    """
    if "/" in token:
        return
    names: tuple[str, ...]
    stem = token.rsplit(".", 1)[-1]
    if token.startswith("."):
        try:
            token = resolve_name(token, directory)
        except ImportError:
            # Beyond the indexed package, keep every plausible module owner.
            token = stem
        names = (token,)
    else:
        local = f"{directory}.{token}"
        # A dotted import may start at the script directory or repository root.
        # Keep separate edges so either unsafe package removes the caller.
        if local in modules and "." in token and token in modules:
            names = (local, token)
        else:
            names = (local if local in modules else token,)
    for name in names:
        if candidates := modules.get(name) or modules.get(stem):
            yield candidates
        # A parent initializer and its submodule can be separate resources.
        parts = name.split(".", depth)
        for size in range(1, len(parts)):
            if owners := modules.get(".".join(parts[:size]) + ".__init__"):
                yield owners


def _references(
    text: str,
    file: str,
    paths: Index,
    names: Index,
    modules: Index,
    owners: set[str],
    depth: int,
) -> Iterator[set[str]]:
    """Resolve literal paths, script imports and explicit item mentions.

    Args:
        text: Decoded payload.
        file: Source path.
        paths: Indexed files, item roots and extensionless script paths.
        names: Item IDs, aliases and script filenames.
        modules: Extensionless import names to script owners.
        owners: Item roots containing this file.
        depth: Maximum indexed path depth.

    Yields:
        Candidate owners per reference. Unknown words have no candidates.
    """
    bases = {posixpath.dirname(file), *(owner for owner in owners if owner != file)}
    directory = posixpath.dirname(file).replace("/", ".")
    # Match explicit imports in examples too, including compact python -m calls.
    for match in _MODULE.finditer(text):
        yield from _module_targets(match[1], modules, directory, depth)
    # Follow the import list through aliases, comments and line continuations.
    # An unrelated identifier such as def __init__ is never a module lookup.
    for statement in _IMPORT.finditer(text):
        prefix = statement[1] or ""
        if prefix and not prefix.endswith("."):
            prefix += "."
        position = statement.end()
        while item := _IMPORT_NAME.match(text, position):
            yield from _module_targets(prefix + item[1], modules, directory, depth)
            if not item[2]:
                break
            position = item.end()
    for token in _tokens(text, file):
        if not token:
            continue
        if ("/" in token or "." in token or " " in token) and (
            targets := _path_targets(token, bases, paths, depth)
        ):
            yield targets
            continue
        name = token.lstrip("./")
        if candidates := names.get(name):
            yield candidates


def _graph(
    vendor: Vendor,
    publisher: str,
    declarations: Declarations,
    root: Path,
    imported: bool,
    migrations: Mapping[str, str],
) -> tuple[Index, Index, Index, Index, Index]:
    """Index all item paths and file owners at the original pin.

    Args:
        vendor: Import policy.
        publisher: Qualified identity prefix.
        declarations: Slices after preference exclusions.
        root: Pinned tree.
        imported: Whether the publisher has its own manifest and dependency pass.
        migrations: Identity moves used by normal inventory resolution.

    Returns:
        Reverse edges, file owners, mentions by source file, the qualified
        identities of each distinct item path and declared dependencies by ID.

    Raises:
        ValueError: For a broken dependency or unreadable payload.
    """
    reverse: Index = defaultdict(set)
    files: Index = defaultdict(set)
    names: Index = defaultdict(set)
    paths: Index = defaultdict(set)
    mentions: Index = defaultdict(set)
    modules: Index = defaultdict(set)
    capabilities: dict[str, str] = {}
    resources: dict[str, str] = {}
    packages = []
    for package, aliases in declarations:
        key = PackageId(publisher=publisher, name=package.id)
        projected = project_package(package=package, package_id=key)
        packages.append((key, projected))
        for cap in projected.capabilities:
            identity = f"{key}:{cap.role}/{cap.id}"
            if identity in capabilities:
                raise ValueError(f"Ambiguous security dependency {identity!r}")
            capabilities[identity] = cap.path
            stem = PurePosixPath(cap.path).stem
            for name in (cap.id, f"{cap.role}/{cap.id}", stem, aliases.get(stem, stem)):
                names[name].add(cap.path)
        for resource in projected.resources:
            identity = f"{key}:resource/{resource.id}"
            if identity in resources:
                raise ValueError(f"Ambiguous security dependency {identity!r}")
            resources[identity] = resource.path
            names[resource.id].add(resource.path)
            names[f"resource/{resource.id}"].add(resource.path)
    known = capabilities.keys() | resources.keys()
    dependencies: Index = {}
    for key, package in packages:
        for cap in package.capabilities:
            required: set[str] = set()
            dependencies[f"{key}:{cap.role}/{cap.id}"] = required
            for selectors, targets_by_id in (
                (cap.requires, capabilities),
                (cap.resources, resources),
            ):
                for selector in selectors:
                    target_id = migrate(
                        selector=selector,
                        migrations=migrations,
                        identities=known,
                    )
                    # Other publishers have separate path namespaces. The recursive
                    # inventory pass validates and binds their exported identities.
                    if imported and not target_id.startswith(publisher + "/"):
                        continue
                    targets = {
                        identity
                        for identity in targets_by_id
                        if matches(selector=target_id, identity=identity)
                    }
                    if not targets:
                        raise ValueError(f"Unresolved security dependency {selector!r}")
                    required.update(targets)
                    for target in targets:
                        reverse[targets_by_id[target]].add(cap.path)
    for path in sorted(set(capabilities.values()) | set(resources.values())):
        if path != PurePosixPath(path).as_posix():
            raise ValueError(f"Noncanonical security item path: {path!r}")
        source = source_path(root=root, relative=path)
        reverse.setdefault(path, set())
        paths[path].add(path)
        names[source.name].add(path)
        for member in walk_files(root=source) if source.is_dir() else (source,):
            relative = member.relative_to(root).as_posix()
            if member.stat().st_nlink > 1:
                raise ValueError(f"Ambiguous security file alias: {relative}")
            files[relative].add(path)
            paths[relative].add(path)
            # Index directories inside an item, but never a shared parent
            # such as skills/ or scripts/ as a dependency on every sibling.
            for parent in PurePosixPath(relative).parents:
                if str(parent) == path or not parent.is_relative_to(path):
                    break
                paths[str(parent)].add(path)
            if member.suffix.lower() in _SCRIPT_SUFFIXES:
                names[member.name].add(path)
                modules[member.stem].add(path)
                module = posixpath.splitext(relative)[0]
                paths[module].add(path)
                modules[module.replace("/", ".")].add(path)
                if member.name == "__init__.py":
                    package_name = posixpath.dirname(module).replace("/", ".")
                    modules[package_name].add(path)
                    modules[member.parent.name].add(path)
    depth = max((path.count("/") + 1 for path in paths), default=0)
    for file, owners in sorted(files.items()):
        for owner in owners:
            reverse[owner].update(owners)
        data = read_bounded(
            path=root / file,
            vendor=vendor.id,
            limits=vendor.ingest_limits or DEFAULT_LIMITS,
        )
        # Binary assets still count toward retirement and can be targets.
        try:
            if b"\x00" in data:
                raise UnicodeError
            text = data.decode("utf-8")
        except UnicodeError:
            if (
                posixpath.splitext(file)[1].lower()
                in _DOCUMENT_SUFFIXES | _SCRIPT_SUFFIXES
            ):
                raise ValueError(f"Unreadable security source: {file}") from None
            continue
        for targets in _references(text, file, paths, names, modules, owners, depth):
            mentions[file].update(targets)
            if len(targets) == 1:
                reverse[next(iter(targets))].update(owners)
    identities: Index = defaultdict(set)
    for items in (capabilities, resources):
        for identity, path in items.items():
            identities[path].add(identity)
    return reverse, files, mentions, identities, dependencies


def security_closures(
    *,
    vendor: Vendor,
    publisher: str,
    declarations: Declarations,
    root: Path,
    imported: bool,
    migrations: Mapping[str, str],
) -> tuple[ExcludedItem, ...]:
    """Compute each closure independently and enforce the union threshold.

    Args:
        vendor: Import and security policy.
        publisher: Vendor identity prefix.
        declarations: Delivered packages after preference exclusions.
        root: Pinned source tree.
        imported: Whether nested imports are resolved by the publisher.
        migrations: Identity moves used by normal inventory resolution.

    Returns:
        One report row per cause and affected item.

    Raises:
        ValueError: For unresolved items or mandatory retirement.
    """
    reverse, files, mentions, identities, dependencies = _graph(
        vendor, publisher, declarations, root, imported, migrations
    )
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
            ExcludedItem(
                vendor.id,
                path,
                rule.path,
                rule.reason,
                "security",
                rule.cause,
                tuple(sorted(identities[path])),
            )
            for path in closure
        )
    # Recheck the complete mention index against the final union. This
    # catches ambiguous names without rejecting unrelated duplicate names.
    for file, targets in mentions.items():
        if not files[file] <= removed and not targets.isdisjoint(removed):
            raise ValueError(f"Cannot resolve security dependencies in {file!r}")
    # Resolve before removal so an existing identity still wins over a migration.
    known = {identity for ids in identities.values() for identity in ids}

    scope = SelectionScope(
        location=f"vendor:{vendor.id}",
        members=tuple(sorted(known)),
        include=vendor.include,
        exclude=vendor.exclude_selectors,
    )
    roots, excluded, findings, _ = resolve_selectors(
        scopes=(scope,),
        capabilities=set(dependencies),
        migrations=migrations,
        identities=known,
    )
    for finding in findings:
        if finding.code == "selection.invalid-selector":
            raise ValueError(finding.message)
    # Follow declared edges by identity before coalescing repeated source paths.
    blocked = set(excluded)
    selected = dependency_closure(
        graph={key: tuple(sorted(ids)) for key, ids in dependencies.items()},
        roots=set(roots) - blocked,
        blocked=blocked,
    )
    kept = set(selected) - blocked
    delivered = {path for path, ids in identities.items() if not ids.isdisjoint(kept)}
    # An explicit include: [] selects no roots by design (ADR 0001).
    # First-party capabilities can still pull in a vendor resource.
    if removed and not delivered and vendor.include != ():
        raise ValueError(f"Vendor {vendor.id} has an empty retirement baseline")
    affected = removed & delivered
    total_files = sum(not owners.isdisjoint(delivered) for owners in files.values())
    count = sum(not owners.isdisjoint(affected) for owners in files.values())
    if 2 * len(affected) > len(delivered) or 2 * count > total_files:
        raise ValueError(
            f"Retire vendor {vendor.id} in retiredVendors: closure exceeds 50% "
            f"({len(affected)}/{len(delivered)} items, {count}/{total_files} files)"
        )
    return tuple(sorted(rows))


def secure_package(package: Package, removed: set[str]) -> Package:
    """Remove unsafe items, projection bindings and now-unused projected files.

    Args:
        package: Original declaration.
        removed: Union of security closures.

    Returns:
        Package containing only the surviving declarations.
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
