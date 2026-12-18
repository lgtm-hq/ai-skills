"""Slice one vendor tree into canonical plugin directories."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

from ai_skills_engine.frontmatter import (
    frontmatter_error,
    read_frontmatter_name,
    rewrite_frontmatter_name,
)
from ai_skills_engine.registry.exclusions import (
    SKILL_MARKER,
    exclusion_for,
    reject_explicit,
    require_matched,
)
from ai_skills_engine.registry.ingest_budget import IngestBudget
from ai_skills_engine.registry.ingest_checks import (
    read_bounded,
    safe_diagnostic,
    validate_input_tree,
)
from ai_skills_engine.registry.plugin_bake_result import PluginBakeResult
from ai_skills_engine.registry.plugin_ingest import scan_plugin
from ai_skills_engine.registry.plugin_manifest import write_plugin_manifests
from ai_skills_engine.registry.plugin_version import plugin_version
from ai_skills_engine.registry.registry import GLOB_METACHARS
from ai_skills_engine.registry.safe_tree import (
    _copy_file_nofollow,
    contained_path,
    copy_tree,
    install_directory,
    iter_directory_entries,
    validate_internal_references,
    validate_tree,
    walk_files,
)
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.registry.vendor_plugin import VendorPlugin

_AGENTS_DIRECTORY = "agents"


def bake_vendor_plugins(
    *,
    vendor: Vendor,
    vendor_root: Path,
    output_root: Path,
    candidates: list[str] | None = None,
) -> tuple[PluginBakeResult, ...]:
    """Bake every plugin slice declared for ``vendor``.

    Args:
        vendor: Registry record.
        vendor_root: Unpacked pinned vendor tree.
        output_root: ``plugins-baked`` directory receiving plugin trees.
        candidates: Optional accumulator of wildcard-discovered skill paths,
            excluded or not, relative to the vendor tree.

    Returns:
        One result per declared plugin, in registry order.

    Raises:
        ValueError: If a declared path is missing, a symlink is present, a
            path escapes the vendor tree, a skill name collides inside
            one plugin, or a path exclusion matches nothing or covers an
            explicitly declared item.
    """
    discovered = [] if candidates is None else candidates
    contained_path(path=vendor_root, root=vendor_root)
    validate_input_tree(root=vendor_root, vendor=vendor.id, limits=vendor.ingest_limits)
    # Public callers receive no partial plugin on any ingestion rejection.
    for plugin in vendor.plugins:
        if (output_root / plugin.id).exists(follow_symlinks=False):
            raise FileExistsError(f"plugin output already exists: {plugin.id}")
    with TemporaryDirectory(prefix="ai-skills-slice-") as temporary:
        # Envelope writes reject symlinks below their destination, so stage
        # under the resolved temporary directory (macOS /var, a linked TMPDIR).
        staged = Path(temporary).resolve()
        results = tuple(
            _bake_plugin(
                vendor=vendor,
                plugin=plugin,
                vendor_root=vendor_root,
                output_root=staged,
                candidates=discovered,
            )
            for plugin in vendor.plugins
        )
        require_matched(
            vendor=vendor.id,
            exclusions=vendor.exclude,
            items=((path, SKILL_MARKER) for path in discovered),
            delivered=(
                *(
                    (PurePosixPath(path).parent.as_posix(), SKILL_MARKER)
                    for result in results
                    for path in result.ingested_skill_md
                ),
                *(
                    (f"{_AGENTS_DIRECTORY}/{stem}.md", None)
                    for result in results
                    for stem in result.agent_stems
                ),
            ),
        )
        output_root.mkdir(parents=True, exist_ok=True)
        for plugin in vendor.plugins:
            install_directory(
                source=staged / plugin.id, destination=output_root / plugin.id
            )
        return results


def discover_skill_relpaths(*, skills_root: Path) -> tuple[str, ...]:
    """Find skill directories under ``skills_root`` without entering them.

    A directory is a skill when it contains ``SKILL.md``. Nested
    ``SKILL.md`` files inside that directory are copied with the skill,
    not discovered as separate skills.

    Args:
        skills_root: Expanded skills-root directory.

    Returns:
        POSIX paths relative to ``skills_root``, sorted.
    """
    found: list[str] = []
    _discover(directory=skills_root, relative="", found=found)
    return tuple(sorted(found))


def _discover(*, directory: Path, relative: str, found: list[str]) -> None:
    """Walk containers until each ``SKILL.md`` directory is recorded.

    Args:
        directory: Current container.
        relative: POSIX path of ``directory`` relative to the skills root.
        found: Accumulator for discovered skill relpaths.
    """
    for child in iter_directory_entries(directory=directory):
        if child.is_symlink():
            msg = f"symlink rejected: {child}"
            raise ValueError(msg)
        if not child.is_dir():
            if not child.is_file():
                msg = f"unsupported file type rejected: {child}"
                raise ValueError(msg)
            continue
        child_relative = f"{relative}/{child.name}" if relative else child.name
        skill_markdown = child / "SKILL.md"
        if skill_markdown.is_symlink():
            msg = f"symlink rejected: {skill_markdown}"
            raise ValueError(msg)
        if skill_markdown.is_file():
            found.append(child_relative)
            continue
        _discover(directory=child, relative=child_relative, found=found)


def expand_skills_roots(*, vendor_root: Path, pattern: str) -> tuple[Path, ...]:
    """Resolve ``skillsRoot`` to concrete directories under ``vendor_root``.

    Args:
        vendor_root: Unpacked vendor tree.
        pattern: Literal relative path or glob.

    Returns:
        Matching directories in path order.

    Raises:
        ValueError: If a match is a symlink, or a literal root is missing.
    """
    if any(char in GLOB_METACHARS for char in pattern):
        matches = []
        for path in sorted(vendor_root.glob(pattern)):
            if path.is_symlink():
                msg = f"symlink rejected: {path}"
                raise ValueError(msg)
            if path.is_dir():
                matches.append(path)
        return tuple(matches)
    path = vendor_root / pattern
    if path.is_symlink():
        msg = f"symlink rejected: {path}"
        raise ValueError(msg)
    if not path.is_dir():
        msg = f"skillsRoot missing: {pattern}"
        raise ValueError(msg)
    return (path,)


def _offered(
    *, vendor: Vendor, path: str, wildcard: bool, candidates: list[str]
) -> bool:
    """Decide whether a skill reaches the slice under the vendor's exclusions.

    Args:
        vendor: Parent vendor with its path exclusions.
        path: Skill directory relative to the vendor tree.
        wildcard: The skill was discovered by ``skills: "*"``.
        candidates: Accumulator of wildcard-discovered skill paths.

    Returns:
        False when an exclusion leaves a discovered skill undelivered.
    """
    if not wildcard:
        reject_explicit(vendor=vendor.id, exclusions=vendor.exclude, path=path)
        return True
    candidates.append(path)
    return (
        exclusion_for(path=path, exclusions=vendor.exclude, marker=SKILL_MARKER) is None
    )


def _bake_plugin(
    *,
    vendor: Vendor,
    plugin: VendorPlugin,
    vendor_root: Path,
    output_root: Path,
    candidates: list[str],
) -> PluginBakeResult:
    """Bake one plugin slice into ``output_root / plugin.id``.

    Args:
        vendor: Parent vendor.
        plugin: Slice to bake.
        vendor_root: Unpacked vendor tree.
        output_root: Baked plugins directory.
        candidates: Accumulator of wildcard-discovered skill paths.

    Returns:
        Record of ingested paths and explode names.

    Raises:
        ValueError: On missing content, dest collisions, or unsafe paths.
        FileExistsError: If the plugin output directory already exists.
    """
    budget = IngestBudget(vendor=vendor.id, limits=vendor.ingest_limits)
    destination = output_root / plugin.id
    if destination.exists(follow_symlinks=False) or destination.is_symlink():
        msg = f"plugin output already exists: {plugin.id}"
        raise FileExistsError(msg)
    destination.mkdir(parents=True)
    skills_destination = destination / "skills"
    skills_destination.mkdir()
    rename_map = dict(plugin.rename_skills)
    ingested: list[str] = []
    explode_names: list[str] = []
    renamed: list[tuple[str, str]] = []
    skills_roots = expand_skills_roots(
        vendor_root=vendor_root,
        pattern=plugin.skills_root,
    )
    if not skills_roots:
        msg = f"skillsRoot matched no directories: {plugin.skills_root}"
        raise ValueError(msg)

    for skills_root in skills_roots:
        selectors = (
            discover_skill_relpaths(skills_root=skills_root)
            if plugin.skills == "*"
            else plugin.skills
        )
        for selector in selectors:
            if not _offered(
                vendor=vendor,
                path=(skills_root / selector).relative_to(vendor_root).as_posix(),
                wildcard=plugin.skills == "*",
                candidates=candidates,
            ):
                continue
            _ingest_skill(
                source=skills_root / selector,
                vendor_root=vendor_root,
                skills_destination=skills_destination,
                rename_map=rename_map,
                ingested=ingested,
                explode_names=explode_names,
                renamed=renamed,
                allow_skip=plugin.skills == "*",
                budget=budget,
            )

    for explicit, marker in (
        *((path, SKILL_MARKER) for path in plugin.extra_skills),
        *((path, None) for path in plugin.extra_files),
        *((f"{_AGENTS_DIRECTORY}/{stem}.md", None) for stem in plugin.agents),
    ):
        reject_explicit(
            vendor=vendor.id, exclusions=vendor.exclude, path=explicit, marker=marker
        )
    for extra in plugin.extra_skills:
        _ingest_skill(
            source=vendor_root / extra,
            vendor_root=vendor_root,
            skills_destination=skills_destination,
            rename_map=rename_map,
            ingested=ingested,
            explode_names=explode_names,
            renamed=renamed,
            allow_skip=False,
            budget=budget,
        )

    applied = {old for old, _new in renamed}
    unused = [old for old, _new in plugin.rename_skills if old not in applied]
    if unused:
        msg = f"plugin {plugin.id} unused renameSkills {unused[0]!r}"
        raise ValueError(msg)

    _copy_extra_files(
        vendor=vendor,
        plugin=plugin,
        vendor_root=vendor_root,
        destination=destination,
        budget=budget,
    )
    agent_stems = _copy_agents(
        vendor=vendor,
        plugin=plugin,
        vendor_root=vendor_root,
        destination=destination,
        budget=budget,
    )
    if not ingested and not agent_stems:
        msg = f"plugin {plugin.id} ingested no skills or agents"
        raise ValueError(msg)
    version = plugin_version(sha=vendor.sha, display_ref=vendor.display_ref)
    write_plugin_manifests(
        destination=destination,
        plugin=plugin,
        vendor=vendor,
        version=version,
    )
    for generated in (
        destination / "plugin.json",
        *(
            destination / name / "plugin.json"
            for name in (".claude-plugin", ".codex-plugin", ".cursor-plugin")
        ),
    ):
        generated.chmod(0o644)
    validate_tree(root=destination)
    # Scan before interpreting links: malformed content cannot leak a value.
    # Link validation is read-only, so one scan covers the published bytes.
    scan_plugin(root=destination, vendor=vendor, plugin=plugin)
    validate_internal_references(root=destination)
    return PluginBakeResult(
        plugin_id=plugin.id,
        version=version,
        ingested_skill_md=tuple(ingested),
        explode_names=tuple(explode_names),
        agent_stems=agent_stems,
        renamed=tuple(renamed),
    )


def _ingest_skill(
    *,
    source: Path,
    vendor_root: Path,
    skills_destination: Path,
    rename_map: dict[str, str],
    ingested: list[str],
    explode_names: list[str],
    renamed: list[tuple[str, str]],
    allow_skip: bool,
    budget: IngestBudget,
) -> None:
    """Copy one skill directory and apply a registry rename if declared.

    Frontmatter ``name`` is always rewritten to the explode directory so
    display-case vendor titles become the kebab-case identity used for
    collisions (ADR-0005).

    Args:
        source: Skill directory in the vendor tree.
        vendor_root: Vendor tree root.
        skills_destination: Baked plugin ``skills/`` directory.
        rename_map: Old basename → new explode name.
        ingested: Accumulator of ingested ``SKILL.md`` relative paths.
        explode_names: Accumulator of post-rename skill directory names.
        renamed: Accumulator of applied ``(old, new)`` pairs.
        allow_skip: When ``True`` (wildcard discovery), a skill whose
            ``SKILL.md`` frontmatter is unusable is reported and skipped
            instead of failing the whole vendor bake.
        budget: Per-plugin bounded copy policy.

    Raises:
        ValueError: If ``SKILL.md`` is missing or the dest name collides.
    """
    if source.is_symlink():
        msg = f"symlink rejected: {source}"
        raise ValueError(msg)
    skill_markdown = source / "SKILL.md"
    if skill_markdown.is_symlink():
        msg = f"symlink rejected: {skill_markdown}"
        raise ValueError(msg)
    if not source.is_dir() or not skill_markdown.is_file():
        msg = f"vendor skill missing SKILL.md: {source}"
        raise ValueError(msg)
    markdown_bytes = read_bounded(
        path=skill_markdown, vendor=budget.vendor, limits=budget.limits
    )
    if allow_skip:
        reason = frontmatter_error(
            text=markdown_bytes.decode("utf-8"),
        )
        if reason is not None:
            print(
                safe_diagnostic(
                    f"bake: skipped {source.relative_to(vendor_root).as_posix()}: "
                    f"{reason}"
                ),
            )
            return
    original_name = source.name
    out_name = rename_map.get(original_name, original_name)
    skill_destination = skills_destination / out_name
    if skill_destination.exists():
        msg = f"skill name collision in plugin: {out_name}"
        raise ValueError(msg)
    copy_tree(
        source=source,
        destination=skill_destination,
        source_root=vendor_root,
        budget=budget,
        skip_root_readme=True,
    )
    dest_markdown = skill_destination / "SKILL.md"
    _drop_repo_layout_readmes(skill_destination=skill_destination)
    dest_markdown.write_text(
        rewrite_frontmatter_name(
            text=dest_markdown.read_text(encoding="utf-8"),
            name=out_name,
        ),
        encoding="utf-8",
    )
    if out_name != original_name:
        renamed.append((original_name, out_name))
    baked_name = read_frontmatter_name(
        text=dest_markdown.read_text(encoding="utf-8"),
    )
    if baked_name != out_name:
        msg = (
            f"SKILL.md frontmatter name {baked_name!r} does not match "
            f"directory {out_name!r}"
        )
        raise ValueError(msg)
    ingested.extend(
        file_path.relative_to(vendor_root).as_posix()
        for file_path in walk_files(root=source)
        if file_path.name == "SKILL.md"
    )
    explode_names.append(out_name)


def _drop_repo_layout_readmes(*, skill_destination: Path) -> None:
    """Remove the skill-root README.md used for upstream repo navigation.

    Those files typically link to ``../../README.md`` and other repo-root
    paths that cannot exist inside a sliced plugin. Nested READMEs that
    other skill files link to are kept. ``SKILL.md`` remains the ingested
    contract.

    Args:
        skill_destination: Copied skill directory under ``skills/``.
    """
    readme = skill_destination / "README.md"
    if readme.is_symlink():
        msg = f"symlink rejected: {readme}"
        raise ValueError(msg)
    if readme.is_file():
        readme.unlink()


def _copy_agents(
    *,
    vendor: Vendor,
    plugin: VendorPlugin,
    vendor_root: Path,
    destination: Path,
    budget: IngestBudget,
) -> tuple[str, ...]:
    """Copy declared agent markdown files into the baked plugin.

    Agents are ingested from ``agents/<stem>.md`` at the vendor-tree root
    (the lab contract; there is no ``renameAgents`` field).

    Args:
        vendor: Parent vendor (for error context).
        plugin: Slice listing agent stems.
        vendor_root: Unpacked vendor tree.
        destination: Baked plugin directory.
        budget: Per-plugin bounded copy policy.

    Returns:
        Ingested agent stems in registry order.

    Raises:
        ValueError: If a declared agent file is missing or a symlink.
    """
    if not plugin.agents:
        return ()
    agents_destination = destination / _AGENTS_DIRECTORY
    agents_destination.mkdir()
    for stem in plugin.agents:
        source = vendor_root / _AGENTS_DIRECTORY / f"{stem}.md"
        if source.is_symlink():
            msg = f"symlink rejected: {source}"
            raise ValueError(msg)
        if not source.is_file():
            msg = (
                f"vendor {vendor.id} plugin {plugin.id} agent missing: "
                f"{PurePosixPath(_AGENTS_DIRECTORY, f'{stem}.md')}"
            )
            raise ValueError(msg)
        contained_path(path=source, root=vendor_root)
        target = agents_destination / f"{stem}.md"
        _copy_file_nofollow(source=source, destination=target, budget=budget)
    return tuple(plugin.agents)


def _copy_extra_files(
    *,
    vendor: Vendor,
    plugin: VendorPlugin,
    vendor_root: Path,
    destination: Path,
    budget: IngestBudget,
) -> None:
    """Copy declared extra files onto the baked plugin root.

    Args:
        vendor: Parent vendor (for error context).
        plugin: Slice listing extra files.
        vendor_root: Unpacked vendor tree.
        destination: Baked plugin directory.
        budget: Per-plugin bounded copy policy.

    Raises:
        ValueError: If a declared extra file is missing, a symlink, or a
            directory.
    """
    for relative in plugin.extra_files:
        source = vendor_root / relative
        if source.is_symlink():
            msg = f"symlink rejected: {source}"
            raise ValueError(msg)
        if not source.is_file():
            msg = (
                f"vendor {vendor.id} plugin {plugin.id} extra file missing: {relative}"
            )
            raise ValueError(msg)
        contained_path(path=source, root=vendor_root)
        _copy_file_nofollow(
            source=source,
            destination=destination / source.name,
            budget=budget,
        )
