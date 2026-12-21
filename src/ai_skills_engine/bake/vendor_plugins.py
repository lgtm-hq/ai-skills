#!/usr/bin/env python3
"""Bake registry plugin slices into a marketplace-shaped plugins-baked tree.

Usage:
    uv run python scripts/bake_vendor_plugins.py
    uv run python scripts/bake_vendor_plugins.py --check
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tarfile
from collections.abc import Mapping
from dataclasses import replace
from http.client import HTTPException, HTTPSConnection
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

from ai_skills_engine.artifacts.upstream_links import FileLinks
from ai_skills_engine.envelopes import check_files
from ai_skills_engine.frontmatter import frontmatter_error, read_frontmatter_name
from ai_skills_engine.paths import resolve_repo_root
from ai_skills_engine.registry.exclusions import SKILL_MARKER, exclusion_for
from ai_skills_engine.registry.ingest_archive import (
    extract_tarball,
    rewrite_tarball_member,
)
from ai_skills_engine.registry.ingest_checks import (
    fail_limit,
    read_bounded,
    read_stream,
    safe_diagnostic,
    validate_input_tree,
)
from ai_skills_engine.registry.ingest_limits import DEFAULT_LIMITS, IngestLimits
from ai_skills_engine.registry.plugin_bake import bake_vendor_plugins, dead_links
from ai_skills_engine.registry.plugin_bake_result import PluginBakeResult
from ai_skills_engine.registry.plugin_ingest import ingest_record
from ai_skills_engine.registry.plugin_manifest import (
    GENERATED_NOTICE,
    bake_lock_vendors,
    plugin_manifest_bytes,
    render_bake_manifest,
    render_marketplace,
)
from ai_skills_engine.registry.plugin_report import (
    collect_agent_collisions,
    collect_skill_collisions,
    collision_error_message,
    render_coverage_report,
)
from ai_skills_engine.registry.plugin_version import plugin_version
from ai_skills_engine.registry.registry import load_registry
from ai_skills_engine.registry.safe_tree import (
    _reject_leftover_backup,
    find_skill_markdown,
    install_directory,
    validate_internal_references,
    validate_tree,
    walk_files,
)
from ai_skills_engine.registry.security import filtered_plugin
from ai_skills_engine.registry.upstream_surfaces import (
    UpstreamSurface,
    find_upstream_surfaces,
    render_upstream_surfaces,
    surfaces_from_json,
    surfaces_to_json,
)
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.registry.vendor_links import symlink_is_content_bearing
from ai_skills_engine.registry.vendor_plugin import (
    PLUGIN_ROOT_RESERVED_NAMES,
    VendorPlugin,
)
from ai_skills_engine.source_cache import SourceCache, materialize

PLUGINS_BAKED_DIRNAME = "plugins-baked"
COVERAGE_FILENAME = "COVERAGE.md"
BAKE_MANIFEST_FILENAME = "BAKE.json"
MARKETPLACE_RELATIVE = Path(".claude-plugin") / "marketplace.json"
_USER_AGENT = "lgtm-hq-ai-skills-vendor-plugin-baker"
_MAX_REDIRECTS = 5
_ALLOWED_FETCH_HOSTS = frozenset({"api.github.com", "codeload.github.com"})
_CLI_FAILURES = (
    OSError,
    TypeError,
    ValueError,
    KeyError,
    AttributeError,
    json.JSONDecodeError,
    RuntimeError,
)
_LOCK_KEYS = (
    "$generated",
    "coverageSha256",
    "coverageInputs",
    "ingestChecks",
    "vendors",
    "files",
)
_COVERAGE_INPUT_KEYS = (
    "skippedByVendor",
    "unusableByVendor",
    "ingestedCounts",
    "fetchedVendors",
    "upstreamSurfaces",
    "collisions",
    "agentCollisions",
    "explodeNameCount",
    "links",
)
UNUSABLE_SKILL = "unusable SKILL.md"
INVALID_FRONTMATTER = "SKILL.md frontmatter is not valid YAML"
_FRONTMATTER_CAUSES = {
    "SKILL.md is missing YAML frontmatter": "SKILL.md has no YAML frontmatter",
    "SKILL.md frontmatter must be a mapping": "SKILL.md frontmatter is not a mapping",
    "SKILL.md frontmatter is missing name": "SKILL.md frontmatter has no name",
}
UNUSABLE_CAUSES = frozenset(
    {UNUSABLE_SKILL, INVALID_FRONTMATTER, *_FRONTMATTER_CAUSES.values()}
)


def first_party_skill_names(*, repo_root: Path) -> frozenset[str]:
    """Return first-party skill directory names under ``skills/``.

    Args:
        repo_root: Repository root.

    Returns:
        Directory names that contain a ``SKILL.md``.
    """
    skills_root = repo_root / "skills"
    if not skills_root.is_dir() or skills_root.is_symlink():
        return frozenset()
    names: set[str] = set()
    for entry in skills_root.iterdir():
        if entry.is_symlink() or not entry.is_dir():
            continue
        if (entry / "SKILL.md").is_file() and not (entry / "SKILL.md").is_symlink():
            names.add(entry.name)
    return frozenset(names)


def bake(
    *,
    repo_root: Path,
    vendor_trees: Mapping[str, Path] | None = None,
) -> None:
    """Slice declared vendor plugins into ``plugins-baked/`` atomically.

    Vendor trees are fetched only for vendors that declare plugin slices.
    Index-only vendors are recorded in the coverage report without a fetch.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
        vendor_trees: Optional vendor-id → unpacked tree mapping for tests.

    Raises:
        RuntimeError: If a GitHub tarball cannot be fetched.
        ValueError: If bake validation or the collision report fails.
    """
    (
        _results,
        _skipped,
        _ingested,
        _fetched,
        skill_collisions,
        agent_collisions,
        _digests,
    ) = collect_bake(
        repo_root=repo_root,
        vendor_trees=vendor_trees,
        install=True,
    )
    if skill_collisions or agent_collisions:
        raise ValueError(
            collision_error_message(
                skill_collisions=skill_collisions,
                agent_collisions=agent_collisions,
            ),
        )


def collect_bake(
    *,
    repo_root: Path,
    vendor_trees: Mapping[str, Path] | None = None,
    install: bool = True,
) -> tuple[
    tuple[PluginBakeResult, ...],
    dict[str, tuple[str, ...]],
    dict[str, int],
    frozenset[str],
    tuple[str, ...],
    tuple[str, ...],
    dict[str, dict[str, str]],
]:
    """Bake plugin slices and return coverage inputs without failing on collisions.

    Writes marketplace, coverage, and ``BAKE.json`` into a staging tree.
    Installs onto ``plugins-baked/`` only when ``install`` is true and the
    collision report is clean. Collision lines are returned to the caller
    so re-pin can summarize them instead of losing the staged snapshot.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
        vendor_trees: Optional vendor-id → unpacked tree mapping for tests.
        install: When true, publish a clean bake onto ``plugins-baked/``.

    Returns:
        Bake results, skipped paths, ingested counts, fetched vendor ids,
        skill collision lines, agent collision lines, and per-plugin
        explode-name → SKILL.md SHA-256 digest maps.

    Raises:
        RuntimeError: If a GitHub tarball cannot be fetched.
        ValueError: If bake validation fails for a reason other than
            unresolved catalog collisions.
    """
    vendors = load_registry(registry_path=repo_root / "vendors.yaml")
    trees = dict(vendor_trees) if vendor_trees is not None else {}
    with TemporaryDirectory(dir=repo_root) as temporary_directory:
        temporary_root = Path(temporary_directory)
        output_root = temporary_root / PLUGINS_BAKED_DIRNAME
        output_root.mkdir()
        (
            results,
            skipped_by_vendor,
            unusable_by_vendor,
            ingested_counts,
            fetched,
            vendors,
        ) = _bake_into(
            vendors=vendors,
            trees=trees,
            temporary_root=temporary_root,
            output_root=output_root,
        )
        skill_collisions = collect_skill_collisions(
            results=results,
            first_party_names=first_party_skill_names(repo_root=repo_root),
        )
        agent_collisions = collect_agent_collisions(results=results)
        upstream_surfaces = {
            vendor.id: surfaces
            for vendor in vendors
            if vendor.id in fetched
            and (
                surfaces := find_upstream_surfaces(
                    vendor=vendor,
                    vendor_root=_vendor_tree_path(
                        vendor_id=vendor.id, trees=trees, temporary_root=temporary_root
                    ),
                )
            )
        }
        explode_name_count = len(
            {name for result in results for name in result.explode_names},
        )
        ingest_checks = ingest_record(vendors=vendors, baked_root=output_root)
        links = {
            result.plugin_id: [item.to_json() for item in result.links]
            for result in results
            if result.links
        }
        coverage = render_coverage_report(
            vendors=vendors,
            skipped_by_vendor=skipped_by_vendor,
            unusable_by_vendor=unusable_by_vendor,
            ingested_counts=ingested_counts,
            fetched_vendors=fetched,
            collisions=skill_collisions,
            upstream_section=tuple(
                render_upstream_surfaces(surfaces=upstream_surfaces)
            ),
            agent_collisions=agent_collisions,
            explode_name_count=explode_name_count,
            ingest_checks=ingest_checks,
            links=links,
        )
        marketplace = render_marketplace(
            plugins=_marketplace_entries(vendors=vendors),
        )
        marketplace_path = output_root / MARKETPLACE_RELATIVE
        marketplace_path.parent.mkdir(parents=True, exist_ok=True)
        marketplace_path.write_text(marketplace, encoding="utf-8")
        (output_root / COVERAGE_FILENAME).write_text(coverage, encoding="utf-8")
        (output_root / BAKE_MANIFEST_FILENAME).write_text(
            render_bake_manifest(
                vendors=vendors,
                coverage=coverage,
                ingest_checks=ingest_checks,
                files=_baked_file_digests(baked_root=output_root),
                coverage_inputs=_coverage_inputs(
                    skipped_by_vendor=skipped_by_vendor,
                    unusable_by_vendor=unusable_by_vendor,
                    ingested_counts=ingested_counts,
                    fetched=fetched,
                    upstream_surfaces=upstream_surfaces,
                    collisions=skill_collisions,
                    agent_collisions=agent_collisions,
                    explode_name_count=explode_name_count,
                    links=links,
                ),
            ),
            encoding="utf-8",
        )
        # Generated aggregates must satisfy the same bounded reads as --check
        # before printing coverage or replacing any published destination.
        for relative in (
            MARKETPLACE_RELATIVE,
            Path(COVERAGE_FILENAME),
            Path(BAKE_MANIFEST_FILENAME),
        ):
            read_bounded(
                path=output_root / relative, vendor="bake", limits=DEFAULT_LIMITS
            )
        print(coverage, end="")
        skill_digests = _skill_digests_from_output(
            output_root=output_root,
            results=results,
        )
        if not skill_collisions and not agent_collisions:
            validate_tree(root=output_root)
            if install:
                install_directory(
                    source=output_root,
                    destination=repo_root / PLUGINS_BAKED_DIRNAME,
                )
        return (
            results,
            skipped_by_vendor,
            ingested_counts,
            fetched,
            skill_collisions,
            agent_collisions,
            skill_digests,
        )


def _skill_body_digest(*, path: Path) -> str:
    """Return a SHA-256 of the SKILL.md body, ignoring YAML frontmatter.

    Bake rewrites frontmatter ``name:`` to the explode directory, so a
    renamed skill's full-file digest always changes. The body is stable
    across that rewrite and is what re-pin uses to detect renames.

    Args:
        path: Baked ``SKILL.md`` path.

    Returns:
        Hex digest of the body (or the whole file when frontmatter is
        absent).
    """
    text = path.read_text(encoding="utf-8")
    parts = text.split("---", 2)
    body = parts[2] if len(parts) >= 3 else text
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _skill_digests_from_output(
    *,
    output_root: Path,
    results: tuple[PluginBakeResult, ...],
) -> dict[str, dict[str, str]]:
    """Return SHA-256 body digests of baked ``SKILL.md`` files keyed by explode name.

    Args:
        output_root: Staged ``plugins-baked`` directory.
        results: Bake results whose explode names are hashed.

    Returns:
        Plugin id → explode name → hex digest.
    """
    digests: dict[str, dict[str, str]] = {}
    for result in results:
        plugin_skills: dict[str, str] = {}
        for name in result.explode_names:
            skill_markdown = (
                output_root / result.plugin_id / "skills" / name / "SKILL.md"
            )
            if skill_markdown.is_symlink() or not skill_markdown.is_file():
                continue
            plugin_skills[name] = _skill_body_digest(path=skill_markdown)
        digests[result.plugin_id] = plugin_skills
    return digests


def check(*, repo_root: Path) -> int:
    """Validate a local ``plugins-baked/`` tree without network access.

    Bake output is a publish-time artifact, not committed repo content
    (ADR-0007). When the tree is absent, ``--check`` succeeds after
    confirming no leftover bake sidecars remain. When the tree is present,
    the same offline lock, coverage, collision, and safety checks run as
    before.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.

    Returns:
        ``0`` when the tree is valid (or absent), otherwise ``1``.
    """
    baked_root = repo_root / PLUGINS_BAKED_DIRNAME
    try:
        _reject_leftover_backup(destination=baked_root)
        if baked_root.is_symlink() or (baked_root.exists() and not baked_root.is_dir()):
            msg = f"Missing generated directory: {baked_root}"
            raise ValueError(msg)
        if not baked_root.is_dir():
            load_registry(registry_path=repo_root / "vendors.yaml")
            return 0
        _check_baked_output(repo_root=repo_root)
    except _CLI_FAILURES as error:
        print(safe_diagnostic(str(error)), file=sys.stderr)
        return 1
    return 0


def _bake_into(
    *,
    vendors: tuple[Vendor, ...],
    trees: dict[str, Path],
    temporary_root: Path,
    output_root: Path,
) -> tuple[
    tuple[PluginBakeResult, ...],
    dict[str, tuple[str, ...]],
    dict[str, dict[str, str]],
    dict[str, int],
    frozenset[str],
    tuple[Vendor, ...],
]:
    """Materialize vendor trees and bake declared plugin slices.

    Args:
        vendors: Registry vendors.
        trees: Optional pre-unpacked vendor trees keyed by vendor id.
        temporary_root: Scratch directory for fetched archives.
        output_root: Destination for baked plugin trees.

    Returns:
        Bake results, skipped SKILL.md paths, the reason each discovered but
        unusable SKILL.md was skipped, ingested counts, and the set of vendor
        ids whose trees were materialized.
    """
    results: list[PluginBakeResult] = []
    skipped_by_vendor: dict[str, tuple[str, ...]] = {}
    unusable_by_vendor: dict[str, dict[str, str]] = {}
    ingested_counts: dict[str, int] = {}
    resolved: dict[str, Vendor] = {}
    fetched: set[str] = set()
    for vendor in vendors:
        if not vendor.plugins:
            continue
        vendor_root = _materialize_vendor_tree(
            vendor=vendor,
            trees=trees,
            temporary_root=temporary_root,
        )
        fetched.add(vendor.id)
        candidates: list[str] = []
        plugin_results = bake_vendor_plugins(
            vendor=vendor,
            vendor_root=vendor_root,
            output_root=output_root,
            candidates=candidates,
            resolved=resolved,
        )
        results.extend(plugin_results)
        ingested: set[str] = set()
        for result in plugin_results:
            ingested.update(result.ingested_skill_md)
        skipped_by_vendor[vendor.id] = tuple(
            path
            for path in find_skill_markdown(root=vendor_root)
            if path not in ingested
        )
        unusable_by_vendor[vendor.id] = _unusable_skills(
            vendor=vendor,
            vendor_root=vendor_root,
            skipped=skipped_by_vendor[vendor.id],
            candidates=frozenset(candidates),
        )
        ingested_counts[vendor.id] = sum(
            len(find_skill_markdown(root=output_root / result.plugin_id))
            for result in plugin_results
        )
        for result in plugin_results:
            for old, new in result.renamed:
                print(
                    f"bake: {vendor.id}:{old} RENAMED -> "
                    f"{result.plugin_id}/skills/{new}",
                )
    return (
        tuple(results),
        skipped_by_vendor,
        unusable_by_vendor,
        ingested_counts,
        frozenset(fetched),
        tuple(resolved.get(v.id, v) for v in vendors),
    )


def _unusable_skills(
    *,
    vendor: Vendor,
    vendor_root: Path,
    skipped: tuple[str, ...],
    candidates: frozenset[str],
) -> dict[str, str]:
    """Explain each discovered skill the bake skipped for unusable frontmatter.

    Args:
        vendor: Registry vendor with its path exclusions.
        vendor_root: Materialized vendor tree.
        skipped: Un-ingested ``SKILL.md`` paths.
        candidates: Wildcard-discovered skill directories.

    Returns:
        ``SKILL.md`` path to the frontmatter problem, for discovered skills
        that no exclusion covers.
    """
    unusable: dict[str, str] = {}
    for path in skipped:
        directory = PurePosixPath(path).parent.as_posix()
        if directory not in candidates or exclusion_for(
            path=directory, exclusions=vendor.exclude, marker=SKILL_MARKER
        ):
            continue
        text = read_bounded(
            path=vendor_root / path, vendor=vendor.id, limits=vendor.ingest_limits
        ).decode("utf-8", errors="replace")
        unusable[path] = _unusable_cause(text=text)
    return unusable


def _unusable_cause(*, text: str) -> str:
    """Name why a ``SKILL.md`` is unusable, from a fixed vocabulary.

    The parser's message quotes vendor bytes, and both ``COVERAGE.md`` and
    ``BAKE.json`` ship in the npm package, so only the cause is recorded.

    Args:
        text: ``SKILL.md`` content.

    Returns:
        One of :data:`UNUSABLE_CAUSES`.
    """
    error = frontmatter_error(text=text)
    if error is None:
        return UNUSABLE_SKILL
    return _FRONTMATTER_CAUSES.get(error, INVALID_FRONTMATTER)


def _materialize_vendor_tree(
    *,
    vendor: Vendor,
    trees: dict[str, Path],
    temporary_root: Path,
    prune_content_free_symlinks: bool = True,
) -> Path:
    """Return an unpacked vendor tree from the source cache, fetching on a miss.

    Pinned sources are read through the content-addressed source cache, which
    re-verifies each entry's digest. Only a cache miss reaches the network.

    Args:
        vendor: Registry record.
        trees: Optional local trees keyed by vendor id.
        temporary_root: Scratch directory for tarball extraction.
        prune_content_free_symlinks: Apply the legacy bake-only documentation
            alias exception. Inventory disables this to validate pristine bytes.

    Returns:
        Path to the unpacked vendor tree.

    Raises:
        ValueError: If a provided local tree is unsafe.
        RuntimeError: If GitHub cannot return the pinned tarball or a cache
            entry is corrupted.
    """
    dest = _vendor_tree_path(
        vendor_id=vendor.id, trees=trees, temporary_root=temporary_root
    )
    if vendor.id not in trees:
        materialize(
            cache=SourceCache.default(),
            vendor=vendor,
            dest=dest,
            # Resolve at call time so the module-level fetcher stays patchable.
            fetcher=lambda **kwargs: _fetch_vendor_tree(**kwargs),
        )
    validate_input_tree(root=dest, vendor=vendor.id, limits=vendor.ingest_limits)
    if prune_content_free_symlinks:
        _drop_content_free_symlinks(vendor=vendor, root=dest)
    validate_tree(root=dest)
    return dest


def _vendor_tree_path(
    *, vendor_id: str, trees: Mapping[str, Path], temporary_root: Path
) -> Path:
    """Return where a vendor tree is, or will be, materialized for this bake.

    Args:
        vendor_id: Registry vendor id.
        trees: Optional local trees keyed by vendor id.
        temporary_root: Scratch directory for fetched trees.

    Returns:
        The provided local tree, or the scratch extraction directory.
    """
    return trees.get(vendor_id, temporary_root / f"vendor-{vendor_id}")


def _drop_content_free_symlinks(*, vendor: Vendor, root: Path) -> None:
    """Unlink symlinks outside ingested trees so validation passes.

    Upstream repositories alias documentation files (for example
    ``AGENTS.md -> CLAUDE.md``). The links carry no skill content but the
    symlink-rejecting tree walk fails on them, which fails the whole
    vendor bake. Links at or below an ingested tree — a declared skill
    root, a plugin ``skillsRoot``, or a plugin ``extraSkills`` path —
    are kept so ``validate_tree`` still rejects content-bearing links
    (ADR-0006).

    Args:
        vendor: Registry vendor whose ingested trees are protected.
        root: Materialized vendor tree, pruned in place.
    """
    protected_roots = (
        *vendor.skill_roots,
        *(plugin.skills_root for plugin in vendor.plugins),
        *(extra for plugin in vendor.plugins for extra in plugin.extra_skills),
        *(extra for plugin in vendor.plugins for extra in plugin.extra_files),
        *(f"agents/{name}.md" for plugin in vendor.plugins for name in plugin.agents),
    )
    for directory, _, filenames in root.walk():
        for name in filenames:
            candidate = directory / name
            if not candidate.is_symlink():
                continue
            relative = candidate.relative_to(root).as_posix()
            if symlink_is_content_bearing(
                relative=relative,
                protected_roots=protected_roots,
            ):
                continue
            print(
                safe_diagnostic(
                    f"bake: {vendor.id}: dropped non-skill symlink "
                    f"{relative} -> {candidate.readlink()}"
                ),
            )
            candidate.unlink()


def _fetch_vendor_tree(*, vendor: Vendor, dest: Path) -> dict[str, str]:
    """Download the pinned GitHub tarball into ``dest``.

    Args:
        vendor: Vendor whose ``repo`` and ``sha`` identify the archive.
        dest: Empty directory that will receive the unpacked tree.

    Returns:
        Original targets for the cache. Staged links cannot redirect writes.

    Raises:
        RuntimeError: If GitHub cannot return a complete tarball.
        ValueError: If the archive contains a path escape.
    """
    payload = _http_get_bytes(
        host="api.github.com",
        path=f"/repos/{vendor.repo}/tarball/{vendor.sha}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": _USER_AGENT,
        },
        vendor_id=vendor.id,
        limits=vendor.ingest_limits,
    )
    targets: dict[str, str] = {}
    extract_tarball(
        payload=payload,
        dest=dest,
        vendor=vendor.id,
        limits=vendor.ingest_limits,
        link_targets=targets,
    )
    return targets


def _require_allowed_fetch_host(*, host: str) -> str:
    """Return ``host`` when it is an allowlisted GitHub tarball hostname.

    Args:
        host: Request hostname, optionally with a port or userinfo prefix.

    Returns:
        The lowercase hostname without a port.

    Raises:
        RuntimeError: If the host is not ``api.github.com`` or
            ``codeload.github.com``.
    """
    hostname = host.split("@")[-1].split(":")[0].lower()
    if hostname not in _ALLOWED_FETCH_HOSTS:
        msg = f"Refusing fetch from unexpected host {host!r}"
        raise RuntimeError(msg)
    return hostname


def _redirect_request(*, location: str, current_host: str) -> tuple[str, str]:
    """Parse a tarball redirect into an allowlisted host and path.

    Args:
        location: Absolute or host-relative ``Location`` header.
        current_host: Host of the response that issued the redirect.

    Returns:
        Next TLS host and request path (including query string).

    Raises:
        RuntimeError: If the redirect is not HTTPS GitHub/codeload.
    """
    parsed = urlparse(location)
    scheme = parsed.scheme.lower()
    if scheme and scheme != "https":
        msg = f"Refusing non-HTTPS tarball redirect to {location!r}"
        raise RuntimeError(msg)
    if parsed.hostname:
        next_host = _require_allowed_fetch_host(host=parsed.hostname)
    else:
        next_host = current_host
    next_path = parsed.path or "/"
    if parsed.query:
        next_path = f"{next_path}?{parsed.query}"
    return next_host, next_path


def _http_get_bytes(
    *,
    host: str,
    path: str,
    headers: dict[str, str],
    redirects: int = _MAX_REDIRECTS,
    vendor_id: str = "unknown",
    limits: IngestLimits = DEFAULT_LIMITS,
) -> bytes:
    """GET ``path`` on ``host`` and follow a bounded number of redirects.

    Args:
        host: TLS host name.
        path: Request path including query string.
        headers: HTTP headers.
        redirects: Remaining redirects allowed.
        vendor_id: Consumer vendor alias.
        limits: Effective download policy.

    Returns:
        Response body.

    Raises:
        RuntimeError: On HTTP errors, truncated redirects, disallowed
            hosts, or transport failures.
    """
    host = _require_allowed_fetch_host(host=host)
    # nosemgrep - allowlisted GitHub/codeload hosts; Python 3.13 verifies TLS.
    connection = HTTPSConnection(host=host, timeout=60)
    try:
        connection.request(method="GET", url=path, headers=headers)
        response = connection.getresponse()
        status = response.status
        location = response.getheader("Location")
        body = b""
        if status == 200:
            length = response.getheader("Content-Length")
            if length is not None:
                try:
                    declared = int(length)
                except ValueError as error:
                    raise RuntimeError(
                        f"vendor {vendor_id}: {path}: invalid Content-Length"
                    ) from error
                if declared < 0:
                    raise RuntimeError(
                        f"vendor {vendor_id}: {path}: invalid Content-Length"
                    )
                if declared > limits.download_bytes:
                    fail_limit(
                        vendor=vendor_id,
                        path=path,
                        limit="downloadBytes",
                        maximum=limits.download_bytes,
                    )
            body = read_stream(
                stream=response,
                vendor=vendor_id,
                path=path,
                maximum=limits.download_bytes,
                limit="downloadBytes",
            )
    except (HTTPException, OSError) as error:
        msg = f"Could not fetch {host}{path}: {error}"
        raise RuntimeError(msg) from error
    finally:
        connection.close()
    if status in {301, 302, 303, 307, 308}:
        if not location or redirects <= 0:
            msg = f"GitHub tarball redirect failed for {host}{path}"
            raise RuntimeError(msg)
        next_host, next_path = _redirect_request(
            location=location,
            current_host=host,
        )
        return _http_get_bytes(
            host=next_host,
            path=next_path,
            headers=headers,
            redirects=redirects - 1,
            vendor_id=vendor_id,
            limits=limits,
        )
    if status != 200:
        msg = f"GitHub returned HTTP {status} for {host}{path}"
        raise RuntimeError(msg)
    return body


def _extract_tarball(
    *,
    payload: bytes,
    dest: Path,
    vendor_id: str = "unknown",
    limits: IngestLimits = DEFAULT_LIMITS,
) -> None:
    """Extract a bounded GitHub archive without publishing a rejected tree.

    Args:
        payload: Gzip-compressed archive bytes.
        dest: Destination for stripped vendor files.
        vendor_id: Consumer vendor alias.
        limits: Effective archive policy.
    """
    extract_tarball(payload=payload, dest=dest, vendor=vendor_id, limits=limits)


def _rewrite_tarball_member(*, member: tarfile.TarInfo) -> tarfile.TarInfo | None:
    """Keep the historical shim for the bounded archive implementation.

    Args:
        member: Original tar header.

    Returns:
        Validated stripped header, or None for the archive root.
    """
    return rewrite_tarball_member(member=member)


def _marketplace_entries(
    *,
    vendors: tuple[Vendor, ...],
) -> list[dict[str, str]]:
    """Build marketplace plugin entries in registry order.

    Versions are pin-derived from the registry, never from on-disk manifests.

    Args:
        vendors: Registry vendors.

    Returns:
        Marketplace plugin objects.
    """
    entries: list[dict[str, str]] = []
    for vendor in vendors:
        for plugin in vendor.plugins:
            entries.append(
                {
                    "name": plugin.id,
                    "description": plugin.description,
                    "version": plugin_version(
                        sha=vendor.sha,
                        display_ref=vendor.display_ref,
                    ),
                    "source": f"./{plugin.id}",
                },
            )
    return entries


def _baked_file_digests(*, baked_root: Path) -> dict[str, str]:
    """Return SHA-256 digests of generated bake files.

    Args:
        baked_root: ``plugins-baked`` directory.

    Returns:
        POSIX relative path → hex digest, excluding ``BAKE.json``.
    """
    digests: dict[str, str] = {}
    for file_path in walk_files(root=baked_root):
        relative = file_path.relative_to(baked_root).as_posix()
        if relative == BAKE_MANIFEST_FILENAME:
            continue
        with file_path.open("rb") as stream:
            digests[relative] = hashlib.file_digest(stream, "sha256").hexdigest()
    return dict(sorted(digests.items()))


def _coverage_inputs(
    *,
    skipped_by_vendor: dict[str, tuple[str, ...]],
    unusable_by_vendor: dict[str, dict[str, str]],
    ingested_counts: dict[str, int],
    fetched: frozenset[str],
    upstream_surfaces: Mapping[str, tuple[UpstreamSurface, ...]],
    collisions: tuple[str, ...],
    agent_collisions: tuple[str, ...],
    explode_name_count: int,
    links: Mapping[str, list[dict[str, object]]],
) -> dict[str, object]:
    """Record coverage renderer inputs for ``--check`` re-render.

    Args:
        skipped_by_vendor: Un-ingested ``SKILL.md`` paths per vendor id.
        unusable_by_vendor: Skipped discovered ``SKILL.md`` paths to reasons.
        ingested_counts: Ingested ``SKILL.md`` counts per vendor id.
        fetched: Vendor ids whose trees were materialized.
        upstream_surfaces: Undelivered hooks and MCP servers per vendor id.
        collisions: Skill explode-name collision lines.
        agent_collisions: Agent-stem collision lines.
        explode_name_count: Unique baked skill names when clean.
        links: Plugin ID to serialized per-file link records (ADR 0012).

    Returns:
        JSON-serializable coverage input object.
    """
    return {
        "skippedByVendor": {
            vendor_id: [safe_diagnostic(path) for path in paths]
            for vendor_id, paths in skipped_by_vendor.items()
        },
        "unusableByVendor": {
            vendor_id: {
                safe_diagnostic(path): safe_diagnostic(reason)
                for path, reason in sorted(reasons.items())
            }
            for vendor_id, reasons in unusable_by_vendor.items()
        },
        "ingestedCounts": dict(ingested_counts),
        "fetchedVendors": sorted(fetched),
        "upstreamSurfaces": surfaces_to_json(surfaces=upstream_surfaces),
        "collisions": list(collisions),
        "agentCollisions": list(agent_collisions),
        "explodeNameCount": explode_name_count,
        "links": {plugin_id: list(records) for plugin_id, records in links.items()},
    }


def _parse_bake_lock(*, lock: object) -> dict[str, object]:
    """Validate ``BAKE.json`` shape before ``--check`` trusts any field.

    Args:
        lock: Parsed JSON value.

    Returns:
        Mapping with the allowlisted lock keys.

    Raises:
        TypeError: If the lock is not a mapping.
        ValueError: If the lock has extra or missing keys.
    """
    mapping = _require_mapping(value=lock, label="BAKE.json")
    _require_exact_keys(mapping=mapping, required=_LOCK_KEYS, label="BAKE.json")
    if mapping["$generated"] != GENERATED_NOTICE:
        msg = "BAKE.json $generated does not match the bake renderer"
        raise ValueError(msg)
    _require_mapping(value=mapping["files"], label="BAKE.json files")
    _parse_coverage_inputs(inputs=mapping["coverageInputs"])
    return mapping


def _parse_coverage_inputs(*, inputs: object) -> dict[str, object]:
    """Validate coverage renderer inputs stored in the lock.

    Args:
        inputs: Parsed ``coverageInputs`` value.

    Returns:
        Mapping with the allowlisted coverage input keys.

    Raises:
        TypeError: If the object is not a mapping.
        ValueError: If the object has extra or missing keys.
    """
    mapping = _require_mapping(value=inputs, label="BAKE.json coverageInputs")
    _require_exact_keys(
        mapping=mapping,
        required=_COVERAGE_INPUT_KEYS,
        label="BAKE.json coverageInputs",
    )
    return mapping


def _require_mapping(*, value: object, label: str) -> dict[str, object]:
    """Return ``value`` when it is a JSON object.

    Args:
        value: Parsed JSON value.
        label: Field name for error messages.

    Returns:
        The mapping.

    Raises:
        TypeError: If ``value`` is not a ``dict``.
    """
    if not isinstance(value, dict):
        msg = f"{label} must be a mapping"
        raise TypeError(msg)
    return value


def _require_exact_keys(
    *,
    mapping: dict[str, object],
    required: tuple[str, ...],
    label: str,
) -> None:
    """Fail closed when a JSON object has extra or missing keys.

    Args:
        mapping: Parsed JSON object.
        required: Allowlisted keys in canonical order.
        label: Field name for error messages.

    Raises:
        ValueError: If a required key is missing or an extra key is present.
    """
    extra = sorted(set(mapping) - set(required))
    missing = [key for key in required if key not in mapping]
    if missing:
        msg = f"{label} missing key: {missing[0]!r}"
        raise ValueError(msg)
    if extra:
        msg = f"{label} unexpected key: {extra[0]!r}"
        raise ValueError(msg)


def _assert_coverage_matches_tree(
    *,
    lock: dict[str, object],
    vendors: tuple[Vendor, ...],
    baked_root: Path,
    results: tuple[PluginBakeResult, ...],
    skill_collisions: tuple[str, ...],
    agent_collisions: tuple[str, ...],
    coverage_text: str,
    coverage_path: Path,
    bake_manifest_path: Path,
) -> None:
    """Re-derive coverage inputs from disk and re-render the report.

    Skipped vendor-tree paths cannot be reconstructed without a fetch.
    Ingested counts, explode names, fetched vendor ids, and collision
    lines are taken from the baked tree so a two-file forge of
    ``COVERAGE.md`` plus ``coverageInputs`` cannot invent ingest stats.

    Args:
        lock: Validated bake lock.
        vendors: Registry vendors.
        baked_root: ``plugins-baked`` directory.
        results: Disk-derived bake results.
        skill_collisions: Skill explode-name collision lines.
        agent_collisions: Agent-stem collision lines.
        coverage_text: Committed ``COVERAGE.md`` bytes as text.
        coverage_path: Path to ``COVERAGE.md`` for error messages.
        bake_manifest_path: Path to ``BAKE.json`` for error messages.

    Raises:
        ValueError: If lock coverage inputs or the committed report drift
            from the baked tree.
    """
    inputs = _parse_coverage_inputs(inputs=lock["coverageInputs"])
    (
        ingested_counts,
        fetched_vendors,
        collisions,
        agent_collision_lines,
        explode_name_count,
    ) = _disk_derived_coverage_inputs(
        baked_root=baked_root,
        vendors=vendors,
        results=results,
        skill_collisions=skill_collisions,
        agent_collisions=agent_collisions,
    )
    if inputs["ingestedCounts"] != ingested_counts:
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    if inputs["fetchedVendors"] != fetched_vendors:
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    if inputs["collisions"] != collisions:
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    if inputs["agentCollisions"] != agent_collision_lines:
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    if inputs["explodeNameCount"] != explode_name_count:
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    skipped_by_vendor = _skipped_by_vendor_from_lock(
        skipped=inputs["skippedByVendor"],
        fetched_vendors=frozenset(fetched_vendors),
    )
    unusable_by_vendor = _unusable_by_vendor_from_lock(
        unusable=inputs["unusableByVendor"], skipped_by_vendor=skipped_by_vendor
    )
    expected_coverage = render_coverage_report(
        vendors=vendors,
        skipped_by_vendor=skipped_by_vendor,
        unusable_by_vendor=unusable_by_vendor,
        ingested_counts=ingested_counts,
        fetched_vendors=frozenset(fetched_vendors),
        collisions=tuple(collisions),
        upstream_section=tuple(
            render_upstream_surfaces(
                surfaces=surfaces_from_json(
                    value=inputs.get("upstreamSurfaces"),
                    fetched_vendors=frozenset(fetched_vendors),
                )
            )
        ),
        agent_collisions=tuple(agent_collision_lines),
        explode_name_count=explode_name_count,
        ingest_checks=ingest_record(vendors=vendors, baked_root=baked_root),
        links={
            result.plugin_id: [item.to_json() for item in result.links]
            for result in results
            if result.links
        },
    )
    if coverage_text != expected_coverage:
        msg = f"Generated file is stale: {coverage_path}"
        raise ValueError(msg)
    expected_digest = hashlib.sha256(
        expected_coverage.encode(encoding="utf-8"),
    ).hexdigest()
    if lock["coverageSha256"] != expected_digest:
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)


def _disk_derived_coverage_inputs(
    *,
    baked_root: Path,
    vendors: tuple[Vendor, ...],
    results: tuple[PluginBakeResult, ...],
    skill_collisions: tuple[str, ...],
    agent_collisions: tuple[str, ...],
) -> tuple[dict[str, int], list[str], list[str], list[str], int]:
    """Build the coverage fields ``--check`` can re-derive without a fetch.

    Args:
        baked_root: ``plugins-baked`` directory.
        vendors: Registry vendors.
        results: Disk-derived bake results.
        skill_collisions: Skill explode-name collision lines.
        agent_collisions: Agent-stem collision lines.

    Returns:
        Ingested counts, fetched vendor ids, skill collision lines, agent
        collision lines, and unique explode-name count.
    """
    ingested_counts: dict[str, int] = {}
    fetched: list[str] = []
    for vendor in vendors:
        if not vendor.plugins:
            continue
        fetched.append(vendor.id)
        ingested_counts[vendor.id] = sum(
            len(find_skill_markdown(root=baked_root / plugin.id))
            for plugin in vendor.plugins
        )
    explode_name_count = len(
        {name for result in results for name in result.explode_names},
    )
    return (
        ingested_counts,
        sorted(fetched),
        list(skill_collisions),
        list(agent_collisions),
        explode_name_count,
    )


def _unusable_by_vendor_from_lock(
    *,
    unusable: object,
    skipped_by_vendor: Mapping[str, tuple[str, ...]],
) -> dict[str, dict[str, str]]:
    """Parse the recorded reasons for discovered skills skipped as unusable.

    Args:
        unusable: Parsed ``unusableByVendor`` value.
        skipped_by_vendor: Parsed skipped paths; every reason names one.

    Returns:
        Vendor id to ``SKILL.md`` path to reason.

    Raises:
        TypeError: If a value is not a mapping of strings.
        ValueError: If a vendor or path was not skipped.
    """
    mapping = _require_mapping(value=unusable, label="BAKE.json unusableByVendor")
    parsed: dict[str, dict[str, str]] = {}
    for vendor_id, reasons in mapping.items():
        label = f"BAKE.json unusableByVendor[{vendor_id!r}]"
        if vendor_id not in skipped_by_vendor:
            msg = f"BAKE.json unusableByVendor unexpected vendor: {vendor_id!r}"
            raise ValueError(msg)
        entries = _require_mapping(value=reasons, label=label)
        if any(not isinstance(reason, str) for reason in entries.values()):
            msg = f"{label} must map paths to strings"
            raise TypeError(msg)
        if not set(entries.values()) <= UNUSABLE_CAUSES:
            msg = f"{label} records a cause outside the fixed vocabulary"
            raise ValueError(msg)
        if not set(entries) <= set(skipped_by_vendor.get(vendor_id, ())):
            msg = f"{label} names a path that was not skipped"
            raise ValueError(msg)
        parsed[vendor_id] = {path: str(reason) for path, reason in entries.items()}
    return parsed


def _links_from_lock(
    *, links: object, plugin_ids: frozenset[str]
) -> dict[str, tuple[FileLinks, ...]]:
    """Parse the link records the bake stored for ``--check``.

    Args:
        links: Parsed ``coverageInputs.links`` value.
        plugin_ids: Plugin IDs declared in the registry.

    Returns:
        Plugin ID to per-file link records.

    Raises:
        TypeError: If a record has the wrong shape.
        ValueError: If a plugin is unknown or a record is empty.
    """
    mapping = _require_mapping(value=links, label="BAKE.json links")
    parsed: dict[str, tuple[FileLinks, ...]] = {}
    for plugin_id, records in mapping.items():
        if plugin_id not in plugin_ids:
            msg = f"BAKE.json links unexpected plugin: {plugin_id!r}"
            raise ValueError(msg)
        if not isinstance(records, list) or not records:
            msg = f"BAKE.json links[{plugin_id!r}] must be a non-empty list"
            raise TypeError(msg)
        parsed[plugin_id] = tuple(
            FileLinks.from_json(
                _require_mapping(value=item, label=f"BAKE.json links[{plugin_id!r}]")
            )
            for item in records
        )
    return parsed


def _skipped_by_vendor_from_lock(
    *,
    skipped: object,
    fetched_vendors: frozenset[str],
) -> dict[str, tuple[str, ...]]:
    """Parse lock skipped paths that cannot be reconstructed offline.

    Args:
        skipped: Parsed ``skippedByVendor`` value.
        fetched_vendors: Vendor ids that declared plugin slices.

    Returns:
        Vendor id → skipped ``SKILL.md`` paths.

    Raises:
        TypeError: If skipped values are not lists of strings.
        ValueError: If skipped keys are not fetched vendors.
    """
    mapping = _require_mapping(value=skipped, label="BAKE.json skippedByVendor")
    extra = sorted(set(mapping) - fetched_vendors)
    if extra:
        msg = f"BAKE.json skippedByVendor unexpected vendor: {extra[0]!r}"
        raise ValueError(msg)
    parsed: dict[str, tuple[str, ...]] = {}
    for vendor_id, paths in mapping.items():
        if not isinstance(paths, list):
            msg = f"BAKE.json skippedByVendor[{vendor_id!r}] must be a list"
            raise TypeError(msg)
        if any(not isinstance(path, str) for path in paths):
            msg = f"BAKE.json skippedByVendor[{vendor_id!r}] must be strings"
            raise TypeError(msg)
        parsed[vendor_id] = tuple(paths)
    return parsed


def _check_baked_output(*, repo_root: Path) -> None:
    """Fail closed if local bake output is missing, stale, or unsafe.

    Args:
        repo_root: Repository root.

    Raises:
        ValueError: If the tree does not match the registry or is unsafe.
        json.JSONDecodeError: If a local bake manifest is not JSON.
    """
    vendors = load_registry(registry_path=repo_root / "vendors.yaml")
    baked_root = repo_root / PLUGINS_BAKED_DIRNAME
    if not baked_root.is_dir() or baked_root.is_symlink():
        msg = f"Missing generated directory: {baked_root}"
        raise ValueError(msg)
    _reject_leftover_backup(destination=baked_root)
    expected_ids = [plugin.id for vendor in vendors for plugin in vendor.plugins]
    allowed_root = {
        BAKE_MANIFEST_FILENAME,
        COVERAGE_FILENAME,
        ".claude-plugin",
        *expected_ids,
    }
    for path in baked_root.iterdir():
        if path.is_symlink():
            raise ValueError(safe_diagnostic(f"symlink rejected: {path}"))
        expected_directory = path.name in {*expected_ids, ".claude-plugin"}
        if (
            path.name in allowed_root
            and (path.is_dir() if expected_directory else path.is_file()) is False
        ):
            raise ValueError(safe_diagnostic(f"unsupported generated path: {path}"))
        if path.name not in allowed_root:
            raise ValueError(
                safe_diagnostic(f"unexpected path in plugins-baked: {path.name!r}")
            )
    marketplace_dir = baked_root / ".claude-plugin"
    if marketplace_dir.is_dir():
        for path in marketplace_dir.iterdir():
            if path.is_symlink() or not path.is_file():
                raise ValueError(safe_diagnostic(f"unsafe marketplace file: {path}"))
            if path.name != "marketplace.json":
                raise ValueError(
                    safe_diagnostic(
                        "unexpected path in plugins-baked/.claude-plugin: "
                        f"{path.name!r}"
                    )
                )
    # Bound and scan actual payloads before hashing or parsing any generated
    # metadata. BAKE.json cannot supply limits, acknowledgements or findings.
    actual_ingest = ingest_record(vendors=vendors, baked_root=baked_root)
    validate_tree(root=baked_root)
    marketplace_file = baked_root / MARKETPLACE_RELATIVE
    if marketplace_file.is_file():
        read_bounded(path=marketplace_file, vendor="bake", limits=DEFAULT_LIMITS)
    coverage_path = baked_root / COVERAGE_FILENAME
    if not coverage_path.is_file():
        msg = f"Missing generated file: {coverage_path}"
        raise ValueError(msg)
    coverage_text = read_bounded(
        path=coverage_path, vendor="bake", limits=DEFAULT_LIMITS
    ).decode("utf-8")
    bake_manifest_path = baked_root / BAKE_MANIFEST_FILENAME
    if not bake_manifest_path.is_file():
        msg = f"Missing generated file: {bake_manifest_path}"
        raise ValueError(msg)
    lock = _parse_bake_lock(
        lock=json.loads(
            read_bounded(
                path=bake_manifest_path, vendor="bake", limits=DEFAULT_LIMITS
            ).decode("utf-8")
        ),
    )
    if lock["ingestChecks"] != actual_ingest:
        raise ValueError("BAKE.json ingestChecks is stale")
    if any(rule.category for vendor in vendors for rule in vendor.exclude):
        manifest = repo_root / "ai-skills.yaml"
        if manifest.is_file():
            from ai_skills_engine.manifest.legacy import legacy_documents
            from ai_skills_engine.manifest.load import read_document

            expected = legacy_documents(read_document(manifest))["vendors.yaml"]
            actual = read_document(repo_root / "vendors.yaml")
            if expected != actual:
                raise ValueError("Stale security declarations in vendors.yaml")
        # Offline checks have no source trees. Bind the saved closure to the
        # current declarations and rows via bake_lock_vendors below. Publication
        # still computes the graph from the pinned trees on every fresh bake.
        entries = lock["vendors"]
        if not isinstance(entries, list):
            raise ValueError("Invalid security bake lock")
        restored = []
        for vendor, entry in zip(vendors, entries, strict=True):
            rows = _require_mapping(value=entry, label="vendor").get("security", [])
            # Index-only vendors have no plugin payload or saved closure.
            seeds = {
                rule.path for rule in vendor.exclude if vendor.plugins and rule.category
            }
            if (
                not isinstance(rows, list)
                or not all(
                    isinstance(row, list)
                    and len(row) == 2
                    and all(isinstance(part, str) for part in row)
                    for row in rows
                )
                or {row[0] for row in rows} != seeds
            ):
                raise ValueError("Invalid security closure in bake lock")
            restored.append(
                replace(vendor, security=tuple((row[0], row[1]) for row in rows))
            )
        vendors = tuple(restored)
    if lock["vendors"] != bake_lock_vendors(vendors=vendors):
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    if lock["files"] != _baked_file_digests(baked_root=baked_root):
        msg = f"Generated file is stale: {bake_manifest_path}"
        raise ValueError(msg)
    actual_ids = sorted(
        path.name
        for path in baked_root.iterdir()
        if path.is_dir() and not path.name.startswith(".")
    )
    if sorted(expected_ids) != actual_ids:
        msg = (
            "plugins-baked plugin directories do not match vendors.yaml: "
            f"expected {expected_ids}, found {actual_ids}"
        )
        raise ValueError(msg)
    links = _links_from_lock(
        links=_parse_coverage_inputs(inputs=lock["coverageInputs"])["links"],
        plugin_ids=frozenset(expected_ids),
    )
    results = _results_from_disk(baked_root=baked_root, vendors=vendors, links=links)
    skill_collisions = collect_skill_collisions(
        results=results,
        first_party_names=first_party_skill_names(repo_root=repo_root),
    )
    agent_collisions = collect_agent_collisions(results=results)
    if skill_collisions or agent_collisions:
        raise ValueError(
            collision_error_message(
                skill_collisions=skill_collisions,
                agent_collisions=agent_collisions,
            ),
        )
    _assert_coverage_matches_tree(
        lock=lock,
        vendors=vendors,
        baked_root=baked_root,
        results=results,
        skill_collisions=skill_collisions,
        agent_collisions=agent_collisions,
        coverage_text=coverage_text,
        coverage_path=coverage_path,
        bake_manifest_path=bake_manifest_path,
    )
    marketplace_path = baked_root / MARKETPLACE_RELATIVE
    expected_marketplace = render_marketplace(
        plugins=_marketplace_entries(vendors=vendors),
    )
    if not marketplace_path.is_file():
        msg = f"Missing generated file: {marketplace_path}"
        raise ValueError(msg)
    actual_marketplace = marketplace_path.read_text(encoding="utf-8")
    if actual_marketplace != expected_marketplace:
        msg = f"Generated file is stale: {marketplace_path}"
        raise ValueError(msg)


def _results_from_disk(
    *,
    baked_root: Path,
    vendors: tuple[Vendor, ...],
    links: Mapping[str, tuple[FileLinks, ...]] | None = None,
) -> tuple[PluginBakeResult, ...]:
    """Rebuild bake results from committed plugin trees for ``--check``.

    Registry fields (pin-derived version, ``renameSkills``, ``agents``,
    and explicit skill selectors) are the source of truth. Disk is only
    accepted when it matches those declarations.

    Args:
        baked_root: ``plugins-baked`` directory.
        vendors: Registry vendors (pin-derived versions and plugin ids).
        links: Plugin ID to the link records the bake reported; their dead
            destinations are the only unresolved relative links accepted.

    Returns:
        Synthetic results used for collision checks.

    Raises:
        ValueError: If a baked skill is missing ``SKILL.md``, frontmatter
            ``name`` does not match the directory, the stamped version
            is not pin-derived, or registry-declared skills/agents/renames
            are missing from the committed tree.
        json.JSONDecodeError: If ``plugin.json`` is invalid.
    """
    results: list[PluginBakeResult] = []
    for vendor in vendors:
        for plugin in vendor.plugins:
            plugin = filtered_plugin(vendor, plugin)
            plugin_dir = baked_root / plugin.id
            manifest = json.loads(
                (plugin_dir / "plugin.json").read_text(encoding="utf-8"),
            )
            expected_version = plugin_version(
                sha=vendor.sha,
                display_ref=vendor.display_ref,
            )
            version = str(manifest["version"])
            if version != expected_version:
                msg = (
                    f"baked plugin {plugin.id} version {version!r} does not "
                    f"match pin-derived {expected_version!r}"
                )
                raise ValueError(msg)
            _assert_host_manifests(
                plugin_dir=plugin_dir,
                plugin=plugin,
                vendor=vendor,
                version=expected_version,
            )
            _assert_canonical_plugin_tree(plugin_dir=plugin_dir, plugin=plugin)
            plugin_links = (links or {}).get(plugin.id, ())
            validate_internal_references(
                root=plugin_dir,
                left=dead_links(plugin_links),
                host_variables=True,
                directories=True,
            )
            explode_names = _baked_explode_names(plugin_dir=plugin_dir)
            disk_agents = _baked_agent_stems(plugin_dir=plugin_dir)
            _assert_plugin_matches_registry(
                plugin=plugin,
                explode_names=explode_names,
                disk_agents=disk_agents,
            )
            results.append(
                PluginBakeResult(
                    plugin_id=plugin.id,
                    version=version,
                    ingested_skill_md=(),
                    explode_names=explode_names,
                    agent_stems=plugin.agents,
                    renamed=plugin.rename_skills,
                    links=plugin_links,
                ),
            )
    return tuple(results)


def _baked_explode_names(*, plugin_dir: Path) -> tuple[str, ...]:
    """Return frontmatter-validated skill directory names under a plugin.

    Args:
        plugin_dir: Baked plugin directory.

    Returns:
        Skill explode names in directory order.

    Raises:
        ValueError: If ``skills/`` is missing or a symlink, a skill
            directory is missing ``SKILL.md``, or frontmatter ``name``
            does not match the directory.
    """
    skills_root = plugin_dir / "skills"
    if skills_root.is_symlink() or not skills_root.is_dir():
        msg = f"baked plugin missing skills directory: {plugin_dir}"
        raise ValueError(msg)
    names: list[str] = []
    for skill_dir in sorted(skills_root.iterdir(), key=lambda path: path.name):
        if skill_dir.is_symlink() or not skill_dir.is_dir():
            continue
        skill_markdown = skill_dir / "SKILL.md"
        if not skill_markdown.is_file() or skill_markdown.is_symlink():
            msg = f"baked skill missing SKILL.md: {skill_dir}"
            raise ValueError(msg)
        baked_name = read_frontmatter_name(
            text=skill_markdown.read_text(encoding="utf-8"),
        )
        if baked_name != skill_dir.name:
            msg = (
                f"SKILL.md frontmatter name {baked_name!r} does "
                f"not match directory {skill_dir.name!r}"
            )
            raise ValueError(msg)
        names.append(baked_name)
    return tuple(names)


def _baked_agent_stems(*, plugin_dir: Path) -> tuple[str, ...]:
    """Return ``agents/*.md`` stems from a baked plugin directory.

    Args:
        plugin_dir: Baked plugin directory.

    Returns:
        Agent stems in filename order.
    """
    agents_dir = plugin_dir / "agents"
    if not agents_dir.is_dir() or agents_dir.is_symlink():
        return ()
    return tuple(
        agent.stem
        for agent in sorted(agents_dir.iterdir(), key=lambda path: path.name)
        if agent.is_file() and not agent.is_symlink() and agent.suffix == ".md"
    )


def _assert_plugin_matches_registry(
    *,
    plugin: VendorPlugin,
    explode_names: tuple[str, ...],
    disk_agents: tuple[str, ...],
) -> None:
    """Fail closed when committed plugin contents lag ``vendors.yaml``.

    Args:
        plugin: Registry plugin declaration.
        explode_names: Skill directory names present on disk.
        disk_agents: Agent stems present on disk.

    Raises:
        ValueError: If rename targets, declared skills, extras, or agents
            do not match the committed tree.
    """
    disk_skills = frozenset(explode_names)
    rename_map = dict(plugin.rename_skills)
    for old, new in plugin.rename_skills:
        if old in disk_skills:
            msg = (
                f"baked plugin {plugin.id} still has pre-rename skill "
                f"{old!r}; expected {new!r}"
            )
            raise ValueError(msg)
        if new not in disk_skills:
            msg = f"baked plugin {plugin.id} missing renamed skill {new!r}"
            raise ValueError(msg)
    expected_names: list[str] = []
    if plugin.skills != "*":
        expected_names.extend(
            _renamed_basename(selector=selector, rename_map=rename_map)
            for selector in plugin.skills
        )
    expected_names.extend(
        _renamed_basename(selector=extra, rename_map=rename_map)
        for extra in plugin.extra_skills
    )
    missing = [name for name in expected_names if name not in disk_skills]
    if missing:
        msg = f"baked plugin {plugin.id} missing declared skill {missing[0]!r}"
        raise ValueError(msg)
    if plugin.skills != "*" and frozenset(explode_names) != frozenset(expected_names):
        extra = sorted(frozenset(explode_names) - frozenset(expected_names))
        msg = f"baked plugin {plugin.id} has undeclared skill {extra[0]!r}"
        raise ValueError(msg)
    if frozenset(disk_agents) != frozenset(plugin.agents):
        msg = (
            f"baked plugin {plugin.id} agents {tuple(disk_agents)!r} do not "
            f"match registry {plugin.agents!r}"
        )
        raise ValueError(msg)


def _assert_host_manifests(
    *,
    plugin_dir: Path,
    plugin: VendorPlugin,
    vendor: Vendor,
    version: str,
) -> None:
    """Require all four host manifests to match the shared envelope generator.

    Args:
        plugin_dir: Baked plugin directory.
        plugin: Registry plugin slice.
        vendor: Parent vendor.
        version: Pin-derived version.

    Raises:
        ValueError: If a host manifest is missing or stale.
    """
    check_files(
        destination=plugin_dir,
        files=plugin_manifest_bytes(plugin=plugin, vendor=vendor, version=version),
    )


_PLUGIN_TOP_LEVEL = PLUGIN_ROOT_RESERVED_NAMES
_ADAPTER_DIRECTORIES = (
    ".claude-plugin",
    ".codex-plugin",
    ".cursor-plugin",
)


def _assert_canonical_plugin_tree(*, plugin_dir: Path, plugin: VendorPlugin) -> None:
    """Reject extra files that bake would never write.

    Args:
        plugin_dir: Baked plugin directory.
        plugin: Registry plugin slice.

    Raises:
        ValueError: If the tree is missing ``skills/``, contains
            undeclared top-level paths, extra adapter files, or
            non-markdown agent files.
    """
    unexpected = sorted(
        child.name
        for child in plugin_dir.iterdir()
        if child.name not in _PLUGIN_TOP_LEVEL
        and child.name not in {PurePosixPath(path).name for path in plugin.extra_files}
    )
    if unexpected:
        msg = f"baked plugin {plugin.id} has unexpected path {unexpected[0]!r}"
        raise ValueError(msg)
    for adapter in _ADAPTER_DIRECTORIES:
        adapter_dir = plugin_dir / adapter
        if not adapter_dir.is_dir():
            continue
        extra = sorted(
            child.name for child in adapter_dir.iterdir() if child.name != "plugin.json"
        )
        if extra:
            msg = (
                f"baked plugin {plugin.id} adapter {adapter} has unexpected "
                f"path {extra[0]!r}"
            )
            raise ValueError(msg)
    skills_root = plugin_dir / "skills"
    if skills_root.is_symlink() or not skills_root.is_dir():
        msg = f"baked plugin {plugin.id} missing skills directory"
        raise ValueError(msg)
    for child in skills_root.iterdir():
        if child.is_symlink() or not child.is_dir():
            msg = f"baked plugin {plugin.id} skills has unexpected path {child.name!r}"
            raise ValueError(msg)
    agents_dir = plugin_dir / "agents"
    if not agents_dir.is_dir():
        return
    for child in agents_dir.iterdir():
        if child.is_dir() or child.suffix != ".md":
            msg = f"baked plugin {plugin.id} has unexpected agent path {child.name!r}"
            raise ValueError(msg)


def _renamed_basename(*, selector: str, rename_map: dict[str, str]) -> str:
    """Return the post-rename skill directory name for a selector path.

    Args:
        selector: POSIX skill path relative to ``skillsRoot`` or repo root.
        rename_map: Old basename → new explode name.

    Returns:
        Directory name hosts will explode.
    """
    original = PurePosixPath(selector).name
    return rename_map.get(original, original)


def main(argv: list[str] | None = None) -> int:
    """Parse CLI arguments and bake or check vendor plugin trees.

    Args:
        argv: CLI arguments, defaulting to process arguments.

    Returns:
        Process exit code.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--vendor-tree",
        action="append",
        default=[],
        metavar="ID=PATH",
        help="Explicit offline snapshots for the compatibility bake",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate local plugins-baked/ without GitHub access",
    )
    parser.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repository root override (default: discover from current directory)",
    )
    args = parser.parse_args(argv)
    repo_root = resolve_repo_root(override=args.repo_root, parser=parser)
    if args.check:
        return check(repo_root=repo_root)
    try:
        from ai_skills_engine.inventory.cli import vendor_roots

        trees = vendor_roots(args.vendor_tree)
        if trees:
            _bake_offline_inputs(repo_root=repo_root, trees=trees)
        else:
            bake(repo_root=repo_root)
    except _CLI_FAILURES as error:
        print(safe_diagnostic(str(error)), file=sys.stderr)
        return 1
    return 0


def _bake_offline_inputs(*, repo_root: Path, trees: dict[str, Path]) -> None:
    """Keep explicit snapshots pristine while applying legacy bake curation.

    Args:
        repo_root: Compatibility registry root.
        trees: Explicit read-only vendor snapshots.

    Raises:
        ValueError: For unknown aliases or unsafe inputs.
    """
    vendors = {
        vendor.id: vendor
        for vendor in load_registry(registry_path=repo_root / "vendors.yaml")
    }
    if unknown := trees.keys() - vendors.keys():
        raise ValueError(f"Unknown --vendor-tree aliases: {sorted(unknown)}")
    with TemporaryDirectory(prefix="ai-skills-offline-") as temporary:
        copies = {}
        for alias, source in trees.items():
            validate_input_tree(
                root=source, vendor=alias, limits=vendors[alias].ingest_limits
            )
            destination = Path(temporary) / alias
            shutil.copytree(src=source, dst=destination, symlinks=True)
            copies[alias] = destination
        bake(repo_root=repo_root, vendor_trees=copies)


if __name__ == "__main__":
    raise SystemExit(main())
