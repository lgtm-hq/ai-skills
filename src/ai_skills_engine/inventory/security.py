"""Static reverse dependencies for accidental vendor security exclusions."""

import posixpath
import re
import shlex
from collections import defaultdict
from collections.abc import Iterator, Mapping
from dataclasses import replace
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

from markdown_it import MarkdownIt

from ai_skills_engine.artifacts.references import destinations, markdown_body
from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.inventory.package_id import PackageId
from ai_skills_engine.inventory.payload import source_path
from ai_skills_engine.inventory.projection import project_package
from ai_skills_engine.manifest.capability import Capability
from ai_skills_engine.manifest.identity import matches
from ai_skills_engine.manifest.migrations import migrate
from ai_skills_engine.manifest.model import Manifest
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

_MARKDOWN = MarkdownIt("commonmark")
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
    r"(?:\s+(?:the\s+)?|\s*\(\s*)"
    r"|\b(?:(?:call|invoke|run|use|load|spawn)_?)?(?:skill|agent)"
    r"""(?:\s*[:(=]\s*|['"]\s*[:,]\s*|\s+)"""
    r"""|\bskill\s+tool\s+with\s+|/[\w.-]+:|`)[\[(]*['"]?(?:[\w.-]+:)?$""",
    re.IGNORECASE,
)
# Match the entire quoted argument, optionally qualified by a publisher.
# Skip comments and unrelated strings so examples inside them are inert.
_STRING = r""""(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*'"""
_VERB = r"(?:call|invoke|run|use|load|spawn)"
_ARGUMENT = r"""(?P<quote>['"])(?:[\w.-]+:)?(?P<name>[\w-]+)(?P=quote)"""
_SCRIPT_CALL = (
    rf"\b(?:(?:(?:{_VERB}_?)?(?:skill|agent)|{_VERB})\s*\(\s*"
    r"(?:(?:skill|agent)\s*=\s*)?"
    # Command arrays such as subprocess.run(["skill", "name"]).
    r"""|\w+\s*\(\s*\[\s*['"](?:skill|agent)['"]\s*,\s*)"""
)
_SHELL_CALL = (
    r"(?:^|(?<=[;&|(`]))[ \t]*(?:(?:if|elif|then|else|while|until|do|!)[ \t]+)*"
    r"(?:skill|agent|invoke)[ \t]+"
)
_SCRIPT = re.compile(rf"#.*|{_STRING}|{_SCRIPT_CALL}{_ARGUMENT}", re.IGNORECASE)
_JS = re.compile(
    rf"//.*|/\*(?s:.*?)\*/|{_STRING}|{_SCRIPT_CALL}{_ARGUMENT}", re.IGNORECASE
)
_SHELL_QUOTES = {
    "'": re.compile("'"),
    "$'": re.compile(r"\\.|'"),
    '"': re.compile(r'\\.|"|\$\(|`'),
}
_HEREDOC_EXPANSIONS = re.compile(r"\\.|\$\(|`")
_SHELL = re.compile(
    r"""#.*|\\.|(?P<continued>\\\Z)|\$'|["'()`]"""
    r"""|(?<!<)<<(?P<tabs>-?)[ \t]*(?P<marker>(?:'[^'\n]*'|"(?:\\.|[^"\\\n])*"|"""
    r"""\\.|[^\s\\'"<>&|;()])+)(?=[\s<>&|;()]|\Z)"""
    rf"|(?:{_SCRIPT_CALL}|{_SHELL_CALL}){_ARGUMENT}"
    rf"|{_SHELL_CALL}(?P<bare>[\w-]+)(?=[\s;&|)`]|$)",
    re.IGNORECASE | re.MULTILINE,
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


def _shell_matches(
    text: str, closing: list[str], outer: re.Pattern[str] = _SHELL
) -> Iterator[re.Match[str]]:
    """Yield calls and redirections, carrying quote state across header lines."""
    position = 0
    while position < len(text):
        syntax = _SHELL_QUOTES.get(closing[-1], _SHELL) if closing else outer
        if not (match := syntax.search(text, position)):
            break
        position = match.end()
        delimiter = match[0]
        if match.lastgroup:
            if match.lastgroup != "marker" or "))" not in closing:  # Skip left shifts.
                yield match
        elif closing and delimiter == closing[-1][-1]:
            closing.pop()
        elif delimiter in ('"', "'", "$'", "`"):
            closing.append(delimiter)
        elif delimiter in ("$(", "("):
            closing.append("))" if text.startswith("((", position - 2) else ")")


def _strip_heredocs(text: str) -> tuple[str, list[str]]:
    """Blank heredocs in declaration order and retain only expanding bodies."""
    lines = text.split("\n")
    closing: list[str] = []
    bodies: list[str] = []
    pending: list[re.Match[str]] = []
    index = 0
    while index < len(lines):
        pending.extend(_shell_matches(lines[index], closing))
        index += 1
        if pending and pending[-1]["continued"]:
            pending.pop()
            continue
        for match in pending:
            if not (marker := match["marker"]):
                continue
            end = shlex.split(marker)[0]
            start = index
            while index < len(lines):
                line = lines[index].removesuffix("\r")
                index += 1
                if (line.lstrip("\t") if match["tabs"] else line) == end:
                    if marker == end:
                        bodies.append("\n".join(lines[start : index - 1]))
                    lines[start:index] = [""] * (index - start)
                    break
        pending.clear()
    return "\n".join(lines), bodies


def _shell_names(text: str, outer: re.Pattern[str] = _SHELL) -> Iterator[str]:
    """Scan commands inside substitutions while skipping literal shell text."""
    if outer is _SHELL and "<<" in text:
        text, bodies = _strip_heredocs(text)
        for body in bodies:
            yield from _shell_names(body, _HEREDOC_EXPANSIONS)
    closing: list[str] = []
    for match in _shell_matches(text, closing, outer):
        if name := match["name"] or match["bare"]:
            yield name
    # Recover commands after an unmatched shell quote.
    if outer is _SHELL and "\n" in text and _SHELL_QUOTES.keys() & set(closing):
        for line in text.splitlines():
            yield from _shell_names(line)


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
    script = suffix in _SCRIPT_SUFFIXES
    if suffix in {".sh", ".bash", ".zsh", ".fish", ".ps1"}:
        yield from _shell_names(decoded)
    elif script:
        syntax = _SCRIPT
        if suffix in {".js", ".mjs", ".cjs", ".ts"}:
            syntax = _JS
        for match in syntax.finditer(decoded):
            if match["name"]:
                yield match["name"]
    for match in _TOKEN.finditer(decoded):
        token = match[0].rstrip(".")
        if (
            "/" in token
            or "." in token
            or not script
            and (
                _CALL.search(decoded, max(0, match.start() - 64), match.start())
                or _ROLE.match(decoded, match.end())
                or any(
                    decoded.endswith(marker, 0, match.start())
                    and decoded.startswith(marker, match.end())
                    for marker in _MARKERS
                )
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


def _import_sources(text: str, file: str) -> Iterator[str]:
    """Restrict import matching to scripts and Markdown code.

    Args:
        text: Decoded payload.
        file: Source path.

    Yields:
        Source code without surrounding prose or frontmatter.
    """
    suffix = posixpath.splitext(file)[1].lower()
    if suffix in _SCRIPT_SUFFIXES:
        yield text
    elif suffix in _DOCUMENT_SUFFIXES:
        _, body = markdown_body(text)
        for token in _MARKDOWN.parse(body):
            if token.type in {"fence", "code_block"}:
                yield token.content
            elif token.type == "inline":
                for child in token.children or ():
                    if child.type == "code_inline":
                        yield child.content


def _imports(text: str) -> Iterator[str]:
    """Read module references from one script or Markdown code example.

    Args:
        text: Source code.

    Yields:
        Literal module names, including compact python -m calls.
    """
    for match in _MODULE.finditer(text):
        yield match[1]
    # Follow the import list through aliases, comments and line continuations.
    # An unrelated identifier such as def __init__ is never a module lookup.
    for statement in _IMPORT.finditer(text):
        prefix = statement[1] or ""
        if prefix and not prefix.endswith("."):
            prefix += "."
        position = statement.end()
        while item := _IMPORT_NAME.match(text, position):
            yield prefix + item[1]
            if not item[2]:
                break
            position = item.end()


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
    for source in _import_sources(text, file):
        for module in _imports(source):
            yield from _module_targets(module, modules, directory, depth)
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
    vendor: Vendor | None,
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
            vendor=vendor.id if vendor else publisher,
            limits=(
                vendor.ingest_limits
                if vendor and vendor.ingest_limits
                else DEFAULT_LIMITS
            ),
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


def _expand(
    seeds: tuple[ExcludedItem, ...],
    reverse: Index,
    files: Index,
    mentions: Index,
    identities: Index,
) -> tuple[ExcludedItem, ...]:
    """Follow callers from excluded paths, preserving each original cause.

    Args:
        seeds: Direct exclusions or local copies of excluded ancestors.
        reverse: Callers by item path.
        files: Item owners by file.
        mentions: Possible targets by referring file.
        identities: Qualified identities by item path.

    Returns:
        Removed items and callers in deterministic order.

    Raises:
        ValueError: For an unknown path or ambiguous surviving reference.
    """
    rows: set[ExcludedItem] = set()
    for seed in seeds:
        pending = {seed.path} if seed.path in reverse else set(files.get(seed.path, ()))
        if not pending:
            raise ValueError(f"Unknown security exclusion: {seed.path!r}")
        closure: set[str] = set()
        while pending:
            path = pending.pop()
            closure.add(path)
            pending.update(reverse[path] - closure)
            rows.add(
                replace(seed, path=path, identities=tuple(sorted(identities[path])))
            )
    # Recheck the complete mention index against the final union. This
    # catches ambiguous names without rejecting unrelated duplicate names.
    removed = {row.path for row in rows}
    for file, targets in mentions.items():
        if not files[file] <= removed and not targets.isdisjoint(removed):
            raise ValueError(f"Cannot resolve security dependencies in {file!r}")
    return tuple(sorted(rows))


def copy_closures(
    *,
    copies: tuple[ExcludedItem, ...],
    vendor: Vendor | None,
    publisher: str,
    packages: tuple[Package, ...],
    root: Path,
    migrations: Mapping[str, str],
) -> tuple[ExcludedItem, ...]:
    """Trace materialized copies in the publisher's own path namespace.

    The retirement threshold belongs to the pin with the original rule.

    Args:
        copies: Excluded ancestors translated to local paths.
        vendor: Import policy for this publisher, if pinned.
        publisher: Local identity prefix.
        packages: Local declarations.
        root: Publisher snapshot.
        migrations: Local identity moves.

    Returns:
        Excluded copies and their transitive local callers.
    """
    reverse, files, mentions, identities, _ = _graph(
        vendor,
        publisher,
        tuple((package, {}) for package in packages),
        root,
        True,
        migrations,
    )
    return _expand(copies, reverse, files, mentions, identities)


def _consumer_scopes(
    consumer: Manifest,
    known: set[str],
    dependencies: Index,
    migrations: Mapping[str, str],
) -> tuple[SelectionScope, ...]:
    """Extend the baseline graph with local roots and their declared edges.

    Args:
        consumer: Importing publisher.
        known: Vendor identities, extended with local declarations.
        dependencies: Vendor dependencies, extended with local edges.
        migrations: Identity moves used by selection.

    Returns:
        Local scopes for the same selector and closure pass as the vendor.
    """
    scopes = []
    edges: dict[str, Capability] = {}
    for declaration in consumer.packages:
        key = PackageId(publisher=consumer.publisher.id, name=declaration.id)
        package = project_package(package=declaration, package_id=key)
        members = [f"{key}:resource/{item.id}" for item in package.resources]
        for cap in package.capabilities:
            identity = f"{key}:{cap.role}/{cap.id}"
            members.append(identity)
            edges[identity] = cap
        known.update(members)
        scopes.append(
            SelectionScope(
                location=str(key),
                members=tuple(members),
                include=package.include,
                exclude=package.exclude,
            )
        )
    capabilities = dependencies.keys() | edges.keys()
    resources = known - capabilities
    for identity, cap in edges.items():
        required: set[str] = set()
        for selectors, candidates in (
            (cap.requires, capabilities),
            (cap.resources, resources),
        ):
            for selector in selectors:
                target = migrate(
                    selector=selector, migrations=migrations, identities=known
                )
                required.update(
                    item
                    for item in candidates
                    if matches(selector=target, identity=item)
                )
        dependencies[identity] = required
    return tuple(scopes)


def security_closures(
    *,
    vendor: Vendor,
    publisher: str,
    declarations: Declarations,
    root: Path,
    imported: bool,
    migrations: Mapping[str, str],
    consumer: Manifest | None = None,
    inherited: tuple[ExcludedItem, ...] = (),
) -> tuple[ExcludedItem, ...]:
    """Compute each closure independently and enforce the union threshold.

    Args:
        vendor: Import and security policy.
        publisher: Vendor identity prefix.
        declarations: Delivered packages after preference exclusions.
        root: Pinned source tree.
        imported: Whether nested imports are resolved by the publisher.
        migrations: Identity moves used by normal inventory resolution.
        consumer: Publisher selecting vendor items from first-party roots.
        inherited: Other mappings' hazards and previously resolved callers.

    Returns:
        One report row per cause and affected item.

    Raises:
        ValueError: For unresolved items or mandatory retirement.
    """
    reverse, files, mentions, identities, dependencies = _graph(
        vendor, publisher, declarations, root, imported, migrations
    )
    seeds = tuple(
        ExcludedItem(
            vendor.id, rule.path, rule.path, rule.reason, "security", rule.cause
        )
        for rule in vendor.exclude_paths
        if rule.category == "security"
    )
    # Local declarations must match. A sibling may expose only a subset
    # of this pin, including a caller without the original unsafe item.
    shared = {row for row in inherited if row.path in files}
    shared.update(
        replace(row, path=path)
        for row in inherited
        for path in reverse
        if path == row.path
        or path.startswith(row.path + "/")
        or row.path.startswith(path + "/")
    )
    rows = _expand((*seeds, *shared), reverse, files, mentions, identities)
    if not rows:
        return ()
    removed = {row.path for row in rows}
    # Resolve before removal so an existing identity still wins over a migration.
    known = {identity for ids in identities.values() for identity in ids}

    scope = SelectionScope(
        location=f"vendor:{vendor.id}",
        members=tuple(sorted(known)),
        include=vendor.include,
        exclude=vendor.exclude_selectors,
    )
    local = (
        _consumer_scopes(consumer, known, dependencies, migrations) if consumer else ()
    )
    roots, excluded, findings, _ = resolve_selectors(
        scopes=(scope, *local),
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
    return rows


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
