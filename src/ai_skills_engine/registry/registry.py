"""Registry parsing, schema validation, and baked-index rendering."""

from __future__ import annotations

import json
import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath
from urllib.parse import urlparse

import yaml

from ai_skills_engine.registry.exclusions import parse_exclusions
from ai_skills_engine.registry.ingest_checks import parse_allow, parse_limits
from ai_skills_engine.registry.ingest_limits import IngestLimits
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.registry.vendor_plugin import (
    PLUGIN_ROOT_RESERVED_NAMES,
    VendorPlugin,
)

_ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_REPO_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
_SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
_VENDOR_REQUIRED_FIELDS = frozenset(
    {"id", "repo", "sha", "skillRoots", "license", "homepage"},
)
_VENDOR_OPTIONAL_FIELDS = frozenset(
    {
        "branch",
        "displayRef",
        "exclude",
        "movedFrom",
        "plugins",
        "retired",
        "ingestAllow",
        "ingestLimits",
    }
)
_VENDOR_FIELDS = _VENDOR_REQUIRED_FIELDS | _VENDOR_OPTIONAL_FIELDS
_PLUGIN_REQUIRED_FIELDS = frozenset(
    {"id", "description", "skillsRoot", "skills"},
)
_PLUGIN_OPTIONAL_FIELDS = frozenset(
    {
        "extraSkills",
        "lifecycle",
        "integration",
        "extraFiles",
        "renameSkills",
        "agents",
        "artifactResources",
        "capabilities",
    },
)
_PLUGIN_FIELDS = _PLUGIN_REQUIRED_FIELDS | _PLUGIN_OPTIONAL_FIELDS
GLOB_METACHARS = frozenset("*?[]{}")
_DOT_PARTS = frozenset({"", ".", ".."})


class UniqueKeyLoader(yaml.SafeLoader):
    """``SafeLoader`` that rejects duplicate mapping keys.

    ``yaml.safe_load`` last-wins on duplicates, which would silently drop a
    colliding ``renameSkills`` entry instead of failing closed.
    """

    def construct_mapping(
        self,
        node: yaml.nodes.MappingNode,
        deep: bool = False,
    ) -> dict[object, object]:
        """Construct a mapping and reject repeated keys.

        Args:
            node: YAML mapping node.
            deep: Whether to construct nested objects deeply.

        Returns:
            The constructed mapping.

        Raises:
            yaml.constructor.ConstructorError: If ``node`` is not a mapping,
                a key is unhashable, or a key is duplicated.
        """
        if not isinstance(node, yaml.nodes.MappingNode):
            raise yaml.constructor.ConstructorError(
                None,
                None,
                f"expected a mapping node, but found {node.id}",
                node.start_mark,
            )
        mapping: dict[object, object] = {}
        for key_node, value_node in node.value:
            key = self.construct_object(key_node, deep=deep)
            try:
                duplicated = key in mapping
            except TypeError as exc:
                raise yaml.constructor.ConstructorError(
                    None,
                    None,
                    f"unhashable mapping key {type(key).__name__}",
                    key_node.start_mark,
                ) from exc
            if duplicated:
                raise yaml.constructor.ConstructorError(
                    None,
                    None,
                    f"duplicate key {key!r}",
                    key_node.start_mark,
                )
            mapping[key] = self.construct_object(value_node, deep=deep)
        return mapping


def load_unique_yaml_text(*, text: str, source: str = "YAML") -> object:
    """Parse YAML text and reject duplicate mapping keys.

    Args:
        text: YAML document.
        source: Label used in error messages.

    Returns:
        The document root.

    Raises:
        ValueError: If the document is invalid YAML or repeats a mapping key.
    """
    try:
        loader = UniqueKeyLoader(text)
        try:
            return loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError as exc:
        msg = f"invalid YAML in {source}: {exc}"
        raise ValueError(msg) from exc


def _load_unique_yaml(*, path: Path) -> object:
    """Parse YAML and reject duplicate mapping keys.

    Args:
        path: YAML file to load.

    Returns:
        The document root.

    Raises:
        ValueError: If the document is invalid YAML or repeats a mapping key.
    """
    return load_unique_yaml_text(
        text=path.read_text(encoding="utf-8"),
        source=path.name,
    )


def catalog_path(root: Path) -> Path:
    """Choose the manifest for migrated repositories.

    Args:
        root: Repository root.

    Returns:
        Authoritative registry, including legacy-only input for old callers.
    """
    manifest = root / "ai-skills.yaml"
    return manifest if manifest.is_file() else root / "vendors.yaml"


def load_registry(*, registry_path: Path) -> tuple[Vendor, ...]:
    """Load and fail-closed validate the vendor registry.

    Args:
        registry_path: Path to the ``vendors.yaml`` registry.

    Returns:
        Validated vendor records in source order.

    Raises:
        TypeError: If registry data has an invalid type.
        ValueError: If the registry violates its schema.
    """
    if registry_path.name == "ai-skills.yaml":
        from ai_skills_engine.manifest.legacy import catalog_documents

        data: object = catalog_documents(registry_path.parent)["vendors.yaml"]
    else:
        data = _load_unique_yaml(path=registry_path)
    if not isinstance(data, dict) or set(data) != {"vendors"}:
        msg = "vendors.yaml must contain exactly one 'vendors' mapping key"
        raise ValueError(msg)
    raw_vendors = data["vendors"]
    if not isinstance(raw_vendors, list) or not raw_vendors:
        msg = "vendors.yaml 'vendors' must be a non-empty list"
        raise ValueError(msg)

    vendors = tuple(
        _parse_vendor(raw_vendor=raw_vendor, position=position)
        for position, raw_vendor in enumerate(raw_vendors, start=1)
    )
    ids = [vendor.id for vendor in vendors]
    if len(ids) != len(set(ids)):
        msg = "vendors.yaml vendor ids must be unique"
        raise ValueError(msg)
    # A stale generated registry must not reintroduce a withdrawn repository.
    manifest = registry_path.with_name("ai-skills.yaml")
    if manifest.is_file():
        from ai_skills_engine.manifest.load import (
            check_retired,
            read_document,
            retired_repos,
        )

        retired = retired_repos(read_document(manifest))
        for vendor in vendors:
            check_retired(retired=retired, repo=vendor.repo, alias=vendor.id)
    sources = [vendor.repo.casefold() for vendor in vendors]
    for vendor in vendors:
        if (
            any(rule.category for rule in vendor.exclude)
            and sources.count(vendor.repo.casefold()) > 1
        ):
            raise ValueError("Security exclusions require a unique source")
    _validate_plugin_id_uniqueness(
        vendors=vendors,
        registry_path=registry_path,
    )
    return vendors


def _parse_vendor(*, raw_vendor: object, position: int) -> Vendor:
    """Validate and convert one raw vendor mapping.

    Args:
        raw_vendor: YAML value for one vendor.
        position: One-based vendor position for error messages.

    Returns:
        Validated vendor record.

    Raises:
        TypeError: If the vendor is not a mapping.
        ValueError: If a required field is invalid.
    """
    if not isinstance(raw_vendor, dict):
        msg = f"Vendor {position} must be a mapping"
        raise TypeError(msg)
    raw_keys = set(raw_vendor)
    missing = _VENDOR_REQUIRED_FIELDS - raw_keys
    unknown = raw_keys - _VENDOR_FIELDS
    if missing or unknown:
        msg = (
            f"Vendor {position} must contain required fields "
            f"{', '.join(sorted(_VENDOR_REQUIRED_FIELDS))}"
            f" and may include optional: {', '.join(sorted(_VENDOR_OPTIONAL_FIELDS))}"
        )
        raise ValueError(msg)
    display_ref: str | None = None
    if "displayRef" in raw_vendor:
        display_ref = _required_string(
            value=raw_vendor["displayRef"],
            field="displayRef",
            position=position,
        )
        if _SHA_PATTERN.fullmatch(display_ref.strip().lower()) is not None:
            # Reject bare SHAs in the consumer-facing pin field.
            msg = f"Vendor {position} displayRef must not be a commit SHA"
            raise ValueError(msg)

    branch = (
        _parse_branch(value=raw_vendor["branch"], position=position)
        if "branch" in raw_vendor
        else None
    )
    vendor_id = _required_string(
        value=raw_vendor["id"],
        field="id",
        position=position,
    )
    if _ID_PATTERN.fullmatch(vendor_id) is None:
        msg = f"Vendor {position} id must be a lowercase slug"
        raise ValueError(msg)
    repo = _required_string(
        value=raw_vendor["repo"],
        field="repo",
        position=position,
    )
    if _REPO_PATTERN.fullmatch(repo) is None:
        msg = f"Vendor {position} repo must be owner/name"
        raise ValueError(msg)
    sha = _required_string(
        value=raw_vendor["sha"],
        field="sha",
        position=position,
    )
    if _SHA_PATTERN.fullmatch(sha) is None:
        msg = f"Vendor {position} sha must be a 40-character lowercase hex commit SHA"
        raise ValueError(msg)
    license_name = _required_string(
        value=raw_vendor["license"],
        field="license",
        position=position,
    )
    homepage = _required_string(
        value=raw_vendor["homepage"],
        field="homepage",
        position=position,
    )
    parsed_homepage = urlparse(homepage)
    if parsed_homepage.scheme not in {"http", "https"} or not parsed_homepage.netloc:
        msg = f"Vendor {position} homepage must be an http(s) URL"
        raise ValueError(msg)
    skill_roots = _parse_skill_roots(
        value=raw_vendor["skillRoots"],
        position=position,
    )
    plugins = (
        _parse_plugins(value=raw_vendor["plugins"], position=position)
        if "plugins" in raw_vendor
        else ()
    )
    exclusions = parse_exclusions(
        raw_vendor.get("exclude", []), label=f"vendor {vendor_id}"
    )
    security_mapping = None
    if any(
        "artifactResources" in item or "capabilities" in item
        for item in raw_vendor.get("plugins", ())
    ):
        from ai_skills_engine.manifest.codec import decode
        from ai_skills_engine.manifest.mapping import VendorMapping
        from ai_skills_engine.manifest.validate import validate_document

        if not any(item.category for item in exclusions):
            raise ValueError("Dependency metadata requires a security exclusion")
        mapping = {"skillRoots": list(skill_roots), "packages": raw_vendor["plugins"]}
        findings = validate_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "registry"},
                "vendors": [
                    {"id": vendor_id, "repo": repo, "sha": sha, "mapping": mapping}
                ],
            }
        )
        if findings:
            raise ValueError(findings[0].message)
        security_mapping = decode(mapping, VendorMapping)
    moved_from = (
        _parse_moved_from(
            value=raw_vendor["movedFrom"],
            current_repo=repo,
            position=position,
        )
        if "movedFrom" in raw_vendor
        else ()
    )
    retired = (
        _parse_retired(
            value=raw_vendor["retired"],
            active_ids=frozenset(plugin.id for plugin in plugins),
            position=position,
        )
        if "retired" in raw_vendor
        else ()
    )
    return Vendor(
        id=vendor_id,
        repo=repo,
        sha=sha,
        skill_roots=skill_roots,
        license=license_name,
        homepage=homepage,
        display_ref=display_ref,
        plugins=plugins,
        branch=branch,
        moved_from=moved_from,
        retired=retired,
        ingest_allow=parse_allow(
            raw_vendor.get("ingestAllow", []), label=f"vendor {vendor_id}"
        ),
        ingest_limits=(
            parse_limits(raw_vendor["ingestLimits"], label=f"vendor {vendor_id}")
            if "ingestLimits" in raw_vendor
            else IngestLimits()
        ),
        exclude=exclusions,
        security_mapping=security_mapping,
    )


def _parse_moved_from(
    *,
    value: object,
    current_repo: str,
    position: int,
) -> tuple[str, ...]:
    """Validate the list of repositories a vendor was previously sourced from.

    Args:
        value: Raw YAML ``movedFrom`` value.
        current_repo: The vendor's current ``repo``.
        position: One-based vendor position for error messages.

    Returns:
        Previous repositories as an immutable tuple.

    Raises:
        ValueError: If the list is empty, malformed, duplicated, or names the
            current repo.
    """
    if not isinstance(value, list) or not value:
        msg = f"Vendor {position} movedFrom must be a non-empty list"
        raise ValueError(msg)
    repos: list[str] = []
    for item in value:
        repo = _required_string(value=item, field="movedFrom", position=position)
        if _REPO_PATTERN.fullmatch(repo) is None:
            msg = f"Vendor {position} movedFrom entries must be owner/name"
            raise ValueError(msg)
        repos.append(repo)
    if len({repo.lower() for repo in repos}) != len(repos):
        msg = f"Vendor {position} movedFrom entries must be unique"
        raise ValueError(msg)
    if current_repo.lower() in {repo.lower() for repo in repos}:
        msg = f"Vendor {position} movedFrom must not list the current repo"
        raise ValueError(msg)
    return tuple(repos)


def _parse_retired(
    *,
    value: object,
    active_ids: frozenset[str],
    position: int,
) -> tuple[tuple[str, str], ...]:
    """Validate package ids retired upstream and their user-facing reasons.

    Args:
        value: Raw YAML ``retired`` mapping of package id to reason.
        active_ids: Package ids the vendor still maps.
        position: One-based vendor position for error messages.

    Returns:
        ``(package id, reason)`` pairs in source order.

    Raises:
        ValueError: If the mapping is empty or malformed, an id is not a slug,
            or a retired id is still mapped.
    """
    if not isinstance(value, dict) or not value:
        msg = f"Vendor {position} retired must be a non-empty mapping"
        raise ValueError(msg)
    retired: list[tuple[str, str]] = []
    for package_id, reason in value.items():
        if not isinstance(package_id, str) or _ID_PATTERN.fullmatch(package_id) is None:
            msg = f"Vendor {position} retired ids must be lowercase slugs"
            raise ValueError(msg)
        if package_id in active_ids:
            msg = f"Vendor {position} retired id is still a plugin: {package_id}"
            raise ValueError(msg)
        retired.append(
            (
                package_id,
                _required_string(value=reason, field="retired", position=position),
            ),
        )
    return tuple(retired)


def _parse_branch(*, value: object, position: int) -> str:
    """Validate a non-SHA Git branch name without resolving it.

    Args:
        value: Raw YAML branch value.
        position: One-based vendor position.

    Returns:
        Branch name suitable for Git's heads ref namespace.

    Raises:
        TypeError: If the branch is not a string.
        ValueError: If it is empty, SHA-shaped, or an invalid ref name.
    """
    branch = _required_string(value=value, field="branch", position=position)
    if _SHA_PATTERN.fullmatch(branch.lower()) is not None:
        msg = f"Vendor {position} branch must not be a commit SHA"
        raise ValueError(msg)
    if any(char in branch for char in "\"'"):
        msg = f"Vendor {position} branch quotes are unsupported by Renovate"
        raise ValueError(msg)
    if (
        branch in {"@", "HEAD"}
        or branch.startswith("-")
        or any(char.isspace() or char in "~^:?*[\\" for char in branch)
        or any(part in branch for part in ("..", "@{", "//"))
        or branch.endswith(".")
        or any(
            not part or part.startswith(".") or part.endswith(".lock")
            for part in branch.split("/")
        )
    ):
        msg = f"Vendor {position} branch must be a valid Git branch name"
        raise ValueError(msg)
    return branch


def _required_string(
    *,
    value: object,
    field: str,
    position: int,
    plugin_id: str | None = None,
) -> str:
    """Return a non-empty string field or raise a schema error.

    Args:
        value: Raw YAML field value.
        field: Field name for the error message.
        position: One-based vendor position for the error message.
        plugin_id: Plugin id when the field belongs to a plugin slice.

    Returns:
        The validated non-empty string.

    Raises:
        TypeError: If the field is not a string.
        ValueError: If the field is blank or contains control characters.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    if not isinstance(value, str):
        msg = f"{where} {field} must be a string"
        raise TypeError(msg)
    if any(ord(char) < 32 or char == "\x7f" for char in value):
        msg = f"{where} {field} must not contain control characters"
        raise ValueError(msg)
    if not value.strip():
        msg = f"{where} {field} must not be empty"
        raise ValueError(msg)
    return value


def _parse_skill_roots(*, value: object, position: int) -> tuple[str, ...]:
    """Validate the non-empty list of POSIX skill-root globs.

    Args:
        value: Raw YAML ``skillRoots`` value.
        position: One-based vendor position for error messages.

    Returns:
        Skill-root patterns as an immutable tuple.

    Raises:
        TypeError: If the roots are not a string list.
        ValueError: If a root is unsafe, blank, or duplicated.
    """
    if not isinstance(value, list) or not value:
        msg = f"Vendor {position} skillRoots must be a non-empty list"
        raise ValueError(msg)
    roots: list[str] = []
    for root in value:
        roots.append(
            _parse_relative_posix_path(
                value=root,
                field="skillRoots",
                position=position,
                allow_glob=True,
            ),
        )
    if len(roots) != len(set(roots)):
        msg = f"Vendor {position} skillRoots entries must be unique"
        raise ValueError(msg)
    return tuple(roots)


def _parse_relative_posix_path(
    *,
    value: object,
    field: str,
    position: int,
    plugin_id: str | None = None,
    allow_glob: bool = False,
) -> str:
    """Return a canonical relative POSIX path, optionally allowing globs.

    Args:
        value: Raw YAML path value.
        field: Field name for error messages.
        position: One-based vendor position for error messages.
        plugin_id: Plugin id when the field belongs to a plugin slice.
        allow_glob: When true, glob metacharacters are allowed (``skillRoots``,
            ``skillsRoot``). Skill-path lists and ``extraSkills`` stay literal.

    Returns:
        Canonical relative POSIX path with no ``.`` / ``..`` / empty components.

    Raises:
        TypeError: If the value is not a string.
        ValueError: If the path is blank, absolute, non-canonical, or unsafe.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    if not isinstance(value, str):
        msg = f"{where} {field} entries must be strings"
        raise TypeError(msg)
    if (
        not value
        or any(ord(char) < 32 or char == "\x7f" for char in value)
        or any(char.isspace() for char in value)
        or "\\" in value
        or value.startswith("/")
        or value.endswith("/")
    ):
        msg = f"{where} {field} entries must be relative, non-empty paths"
        raise ValueError(msg)
    parts = value.split("/")
    if any(part in _DOT_PARTS for part in parts):
        msg = f"{where} {field} entries must be relative, non-empty paths"
        raise ValueError(msg)
    if not allow_glob and any(char in GLOB_METACHARS for char in value):
        msg = f"{where} {field} entries must not contain glob metacharacters"
        raise ValueError(msg)
    return value


def _plugin_where(*, position: int, plugin_id: str | None) -> str:
    """Return a vendor/plugin prefix for schema error messages.

    Args:
        position: One-based vendor position.
        plugin_id: Plugin id when reporting a plugin-field error.

    Returns:
        ``Vendor N`` or ``Vendor N plugin <id>``.
    """
    if plugin_id is None:
        return f"Vendor {position}"
    return f"Vendor {position} plugin {plugin_id}"


def _parse_plugins(*, value: object, position: int) -> tuple[VendorPlugin, ...]:
    """Validate optional plugin slices on one vendor.

    Args:
        value: Raw YAML ``plugins`` value. The key must be omitted or a list;
            ``null`` is rejected.
        position: One-based vendor position for error messages.

    Returns:
        Validated plugin records in source order.

    Raises:
        TypeError: If ``plugins`` is not a list of mappings.
        ValueError: If a plugin slice violates the schema.
    """
    if not isinstance(value, list):
        msg = f"Vendor {position} plugins must be a list"
        raise TypeError(msg)
    plugins = tuple(
        _parse_plugin(raw_plugin=raw_plugin, position=position, index=index)
        for index, raw_plugin in enumerate(value, start=1)
    )
    plugin_ids = [plugin.id for plugin in plugins]
    if len(plugin_ids) != len(set(plugin_ids)):
        msg = f"Vendor {position} plugin ids must be unique"
        raise ValueError(msg)
    rename_targets = [new for plugin in plugins for _, new in plugin.rename_skills]
    if len(rename_targets) != len(set(rename_targets)):
        msg = f"Vendor {position} renameSkills targets must be unique"
        raise ValueError(msg)
    return plugins


def _parse_plugin(
    *,
    raw_plugin: object,
    position: int,
    index: int,
) -> VendorPlugin:
    """Validate and convert one vendor plugin mapping.

    Args:
        raw_plugin: YAML value for one plugin slice.
        position: One-based vendor position for error messages.
        index: One-based plugin position within the vendor.

    Returns:
        Validated plugin record.

    Raises:
        TypeError: If the plugin is not a mapping.
        ValueError: If a required field is invalid.
    """
    if not isinstance(raw_plugin, dict):
        msg = f"Vendor {position} plugin {index} must be a mapping"
        raise TypeError(msg)
    preview_id = raw_plugin.get("id")
    plugin_label = (
        preview_id if isinstance(preview_id, str) and preview_id else str(index)
    )
    raw_keys = set(raw_plugin)
    missing = _PLUGIN_REQUIRED_FIELDS - raw_keys
    unknown = raw_keys - _PLUGIN_FIELDS
    if missing or unknown:
        msg = (
            f"Vendor {position} plugin {plugin_label} must contain required fields "
            f"{', '.join(sorted(_PLUGIN_REQUIRED_FIELDS))}"
            f" and may include optional: {', '.join(sorted(_PLUGIN_OPTIONAL_FIELDS))}"
        )
        raise ValueError(msg)
    plugin_id = _required_string(
        value=raw_plugin["id"],
        field="id",
        position=position,
        plugin_id=plugin_label,
    )
    if _ID_PATTERN.fullmatch(plugin_id) is None:
        msg = f"Vendor {position} plugin {plugin_id} id must be a lowercase slug"
        raise ValueError(msg)
    description = _required_string(
        value=raw_plugin["description"],
        field="description",
        position=position,
        plugin_id=plugin_id,
    )
    skills_root = _parse_relative_posix_path(
        value=raw_plugin["skillsRoot"],
        field="skillsRoot",
        position=position,
        plugin_id=plugin_id,
        allow_glob=True,
    )
    skills = _parse_plugin_skills(
        value=raw_plugin["skills"],
        position=position,
        plugin_id=plugin_id,
    )
    extra_skills = (
        _parse_optional_path_list(
            value=raw_plugin["extraSkills"],
            field="extraSkills",
            position=position,
            plugin_id=plugin_id,
        )
        if "extraSkills" in raw_plugin
        else ()
    )
    extra_files = (
        _parse_extra_files(
            value=raw_plugin["extraFiles"],
            position=position,
            plugin_id=plugin_id,
        )
        if "extraFiles" in raw_plugin
        else ()
    )
    rename_skills = (
        _parse_rename_skills(
            value=raw_plugin["renameSkills"],
            position=position,
            plugin_id=plugin_id,
        )
        if "renameSkills" in raw_plugin
        else ()
    )
    agents = (
        _parse_plugin_agents(
            value=raw_plugin["agents"],
            position=position,
            plugin_id=plugin_id,
        )
        if "agents" in raw_plugin
        else ()
    )
    return VendorPlugin(
        id=plugin_id,
        description=description,
        skills_root=skills_root,
        skills=skills,
        extra_skills=extra_skills,
        extra_files=extra_files,
        rename_skills=rename_skills,
        agents=agents,
        lifecycle=(
            _parse_relative_posix_path(
                value=raw_plugin["lifecycle"],
                field="lifecycle",
                position=position,
                plugin_id=plugin_id,
                allow_glob=False,
            )
            if "lifecycle" in raw_plugin
            else None
        ),
        integration=(
            _parse_relative_posix_path(
                value=raw_plugin["integration"],
                field="integration",
                position=position,
                plugin_id=plugin_id,
                allow_glob=False,
            )
            if "integration" in raw_plugin
            else None
        ),
    )


def _parse_plugin_skills(
    *,
    value: object,
    position: int,
    plugin_id: str,
) -> str | tuple[str, ...]:
    """Validate ``skills: "*"`` or a non-empty list of relative paths.

    Args:
        value: Raw YAML ``skills`` value.
        position: One-based vendor position.
        plugin_id: Plugin id for error messages.

    Returns:
        ``"*"`` or a tuple of paths relative to ``skillsRoot``.

    Raises:
        TypeError: If ``skills`` is neither a string nor a list of strings.
        ValueError: If the selector is empty or uses unsafe paths.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    if value == "*":
        return "*"
    if not isinstance(value, list) or not value:
        msg = f'{where} skills must be "*" or a non-empty list of relative paths'
        raise ValueError(msg)
    if "*" in value:
        msg = f'{where} skills list must not contain "*"; use skills: "*" instead'
        raise ValueError(msg)
    paths = tuple(
        _parse_relative_posix_path(
            value=path,
            field="skills",
            position=position,
            plugin_id=plugin_id,
        )
        for path in value
    )
    if len(paths) != len(set(paths)):
        msg = f"{where} skills paths must be unique"
        raise ValueError(msg)
    return paths


def _parse_optional_path_list(
    *,
    value: object,
    field: str,
    position: int,
    plugin_id: str,
) -> tuple[str, ...]:
    """Validate an optional list of relative POSIX paths.

    Args:
        value: Raw YAML list value.
        field: Field name for error messages.
        position: One-based vendor position.
        plugin_id: Plugin id for error messages.

    Returns:
        Validated relative paths.

    Raises:
        TypeError: If the value is not a list of strings.
        ValueError: If a path is unsafe or duplicated.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    if not isinstance(value, list):
        msg = f"{where} {field} must be a list"
        raise TypeError(msg)
    paths = tuple(
        _parse_relative_posix_path(
            value=path,
            field=field,
            position=position,
            plugin_id=plugin_id,
        )
        for path in value
    )
    if len(paths) != len(set(paths)):
        msg = f"{where} {field} entries must be unique"
        raise ValueError(msg)
    return paths


def _parse_extra_files(
    *,
    value: object,
    position: int,
    plugin_id: str,
) -> tuple[str, ...]:
    """Validate repo-relative files copied to the baked plugin root.

    Args:
        value: Raw YAML ``extraFiles`` list.
        position: One-based vendor position.
        plugin_id: Plugin id for error messages.

    Returns:
        Validated relative file paths.

    Raises:
        TypeError: If the value is not a list of strings.
        ValueError: If the list is empty, a path is unsafe, two paths
            share a basename, or a basename is reserved for generated
            plugin paths.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    paths = _parse_optional_path_list(
        value=value,
        field="extraFiles",
        position=position,
        plugin_id=plugin_id,
    )
    if not paths:
        msg = f"{where} extraFiles must be a non-empty list"
        raise ValueError(msg)
    names = tuple(PurePosixPath(path).name for path in paths)
    if len(names) != len(set(names)):
        msg = f"{where} extraFiles basenames must be unique"
        raise ValueError(msg)
    reserved = sorted(set(names) & PLUGIN_ROOT_RESERVED_NAMES)
    if reserved:
        msg = f"{where} extraFiles basename {reserved[0]!r} is reserved"
        raise ValueError(msg)
    return paths


def _parse_rename_skills(
    *,
    value: object,
    position: int,
    plugin_id: str,
) -> tuple[tuple[str, str], ...]:
    """Validate reviewed skill-directory renames.

    Args:
        value: Raw YAML ``renameSkills`` mapping.
        position: One-based vendor position.
        plugin_id: Plugin id for error messages.

    Returns:
        Ordered ``(old, new)`` kebab-case pairs.

    Raises:
        TypeError: If the value is not a string mapping.
        ValueError: If a name is not kebab-case, is identity, or collides.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    if not isinstance(value, dict):
        msg = f"{where} renameSkills must be a mapping"
        raise TypeError(msg)
    pairs: list[tuple[str, str]] = []
    for raw_old, raw_new in value.items():
        if not isinstance(raw_old, str) or not isinstance(raw_new, str):
            msg = f"{where} renameSkills keys and values must be strings"
            raise TypeError(msg)
        if (
            raw_old != raw_old.strip()
            or raw_new != raw_new.strip()
            or _ID_PATTERN.fullmatch(raw_old) is None
            or _ID_PATTERN.fullmatch(raw_new) is None
        ):
            msg = f"{where} renameSkills keys and values must be lowercase slugs"
            raise ValueError(msg)
        if raw_old == raw_new:
            msg = f"{where} renameSkills must change the skill name"
            raise ValueError(msg)
        pairs.append((raw_old, raw_new))
    sources = [old for old, _ in pairs]
    if len(sources) != len(set(sources)):
        msg = f"{where} renameSkills sources must be unique"
        raise ValueError(msg)
    targets = [new for _, new in pairs]
    if len(targets) != len(set(targets)):
        msg = f"{where} renameSkills targets must be unique"
        raise ValueError(msg)
    return tuple(pairs)


def _parse_plugin_agents(
    *,
    value: object,
    position: int,
    plugin_id: str,
) -> tuple[str, ...]:
    """Validate an optional list of kebab-case agent markdown component names.

    Args:
        value: Raw YAML ``agents`` value. The key must be omitted or a
            non-empty list; ``null`` is rejected. Entries are agent
            ``.md`` stems (issue #377), not host ids.
        position: One-based vendor position.
        plugin_id: Plugin id for error messages.

    Returns:
        Unique kebab-case agent component names in source order.

    Raises:
        TypeError: If ``agents`` is not a string list.
        ValueError: If the list is empty, duplicated, or not kebab-case.
    """
    where = _plugin_where(position=position, plugin_id=plugin_id)
    if not isinstance(value, list):
        msg = f"{where} agents must be a list"
        raise TypeError(msg)
    if not value:
        msg = f"{where} agents must be a non-empty list"
        raise ValueError(msg)
    agents: list[str] = []
    for raw_agent in value:
        if not isinstance(raw_agent, str):
            msg = f"{where} agents entries must be strings"
            raise TypeError(msg)
        if raw_agent != raw_agent.strip() or _ID_PATTERN.fullmatch(raw_agent) is None:
            msg = f"{where} agents entries must be lowercase slugs"
            raise ValueError(msg)
        agents.append(raw_agent)
    if len(agents) != len(set(agents)):
        msg = f"{where} agents entries must be unique"
        raise ValueError(msg)
    return tuple(agents)


def _validate_plugin_id_uniqueness(
    *,
    vendors: tuple[Vendor, ...],
    registry_path: Path,
) -> None:
    """Reject vendor plugin ids and rename targets that collide globally.

    Args:
        vendors: Validated vendor records.
        registry_path: Path to ``vendors.yaml``; sibling ``bundles.yaml``
            supplies first-party plugin ids when present.

    Raises:
        ValueError: If a plugin id is duplicated, collides with a bundle id,
            or a ``renameSkills`` target is reused across vendors.
    """
    first_party = _first_party_plugin_ids(registry_path=registry_path)
    seen: dict[str, str] = {}
    seen_rename_targets: dict[str, str] = {}
    for vendor in vendors:
        for plugin in vendor.plugins:
            if plugin.id in first_party:
                msg = (
                    f"Vendor plugin id {plugin.id!r} collides with a "
                    "first-party plugin id"
                )
                raise ValueError(msg)
            owner = seen.get(plugin.id)
            if owner is not None:
                msg = (
                    f"Vendor plugin ids must be unique across vendors: "
                    f"{plugin.id!r} is declared by {owner} and {vendor.id}"
                )
                raise ValueError(msg)
            seen[plugin.id] = vendor.id
            for _old, new in plugin.rename_skills:
                rename_owner = seen_rename_targets.get(new)
                if rename_owner is not None:
                    msg = (
                        f"renameSkills targets must be unique across vendors: "
                        f"{new!r} is declared by {rename_owner} and {vendor.id}"
                    )
                    raise ValueError(msg)
                seen_rename_targets[new] = vendor.id


def _first_party_plugin_ids(*, registry_path: Path) -> frozenset[str]:
    """Read kebab-case plugin ids from sibling ``bundles.yaml`` when present.

    Args:
        registry_path: Path to ``vendors.yaml``.

    Returns:
        First-party plugin ids, or empty when ``bundles.yaml`` is absent
        (isolated tests without a sibling catalog file).

    Raises:
        ValueError: If ``bundles.yaml`` exists but is malformed, or a group
            is missing a non-empty string ``id``.
        TypeError: If ``groups`` is not a mapping or a group is not a mapping.
    """
    if registry_path.name == "ai-skills.yaml":
        from ai_skills_engine.manifest.legacy import catalog_documents

        groups = catalog_documents(registry_path.parent)["bundles.yaml"]["groups"]
        return frozenset(group["id"] for group in groups.values())
    bundles_path = registry_path.parent / "bundles.yaml"
    if not bundles_path.is_file():
        return frozenset()
    data = _load_unique_yaml(path=bundles_path)
    if not isinstance(data, dict) or "groups" not in data:
        msg = "bundles.yaml must contain a 'groups' mapping"
        raise ValueError(msg)
    groups = data["groups"]
    if not isinstance(groups, dict):
        msg = "bundles.yaml 'groups' must be a mapping"
        raise TypeError(msg)
    ids: set[str] = set()
    for group_key, group in groups.items():
        if not isinstance(group, dict):
            msg = f"bundles.yaml group {group_key!r} must be a mapping"
            raise TypeError(msg)
        plugin_id = group.get("id")
        if not isinstance(plugin_id, str) or not plugin_id.strip():
            msg = f"bundles.yaml group {group_key!r} must have a non-empty string id"
            raise ValueError(msg)
        if _ID_PATTERN.fullmatch(plugin_id) is None:
            msg = f"bundles.yaml group {group_key!r} id must be a lowercase slug"
            raise ValueError(msg)
        ids.add(plugin_id)
    return frozenset(ids)


def discover_skills(
    *,
    paths: list[str],
    skill_roots: tuple[str, ...],
) -> list[dict[str, str]]:
    """Find skill directories represented by ``SKILL.md`` blobs below roots.

    Args:
        paths: POSIX paths returned by a repository tree listing.
        skill_roots: Skill-root paths or globs from the registry.

    Returns:
        Sorted skill records containing stable ``name`` and ``path`` fields.
    """
    skills: list[dict[str, str]] = []
    for path in paths:
        pure_path = PurePosixPath(path)
        if pure_path.name != "SKILL.md":
            continue
        skill_path = pure_path.parent.as_posix()
        if is_within_skill_roots(
            path=skill_path,
            skill_roots=skill_roots,
        ):
            skills.append({"name": pure_path.parent.name, "path": skill_path})
    return sorted(skills, key=lambda skill: skill["path"])


def is_within_skill_roots(
    *,
    path: str,
    skill_roots: tuple[str, ...],
    require_descendant: bool = True,
) -> bool:
    """Return whether a POSIX path is below (or at) a root glob.

    Args:
        path: POSIX path relative to the vendor tree root.
        skill_roots: Root paths or globs configured by the vendor.
        require_descendant: When ``True`` (skill discovery) the path must
            be strictly below a root; when ``False`` a path that names a
            root itself also matches (symlink protection).

    Returns:
        Whether the path matches at least one configured root prefix.
    """
    path_parts = PurePosixPath(path).parts
    for skill_root in skill_roots:
        root_parts = PurePosixPath(skill_root).parts
        if len(path_parts) < len(root_parts):
            continue
        if require_descendant and len(path_parts) == len(root_parts):
            continue
        if all(
            fnmatchcase(name=path_part, pat=root_part)
            for path_part, root_part in zip(
                path_parts,
                root_parts,
                strict=False,
            )
        ):
            return True
    return False


def render_index(*, vendor: Vendor, skills: list[dict[str, str]]) -> str:
    """Render one stable baked vendor index.

    Args:
        vendor: Source registry record.
        skills: Skills discovered from the pinned repository tree.

    Returns:
        Pretty JSON text with a trailing newline.
    """
    payload = {
        "vendor": {
            "id": vendor.id,
            "repo": vendor.repo,
            "sha": vendor.sha,
            "skillRoots": list(vendor.skill_roots),
        },
        "skills": skills,
    }
    return json.dumps(payload, indent=2, sort_keys=True) + "\n"


def validate_index(*, index_path: Path, vendor: Vendor) -> None:
    """Validate a baked index's metadata and skill-list invariants offline.

    Args:
        index_path: Path to the committed vendor JSON index.
        vendor: Registry record that the index must describe.

    Raises:
        ValueError: If the index is absent, malformed, stale, or inconsistent.
        TypeError: If the index skills payload is not a list.
    """
    if not index_path.is_file():
        msg = f"Missing vendor index: {index_path}"
        raise ValueError(msg)
    try:
        payload = json.loads(index_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        msg = f"Invalid JSON in vendor index: {index_path}"
        raise ValueError(msg) from error
    if not isinstance(payload, dict) or set(payload) != {"vendor", "skills"}:
        msg = f"Vendor index {index_path} must contain exactly vendor and skills"
        raise ValueError(msg)
    expected_vendor = {
        "id": vendor.id,
        "repo": vendor.repo,
        "sha": vendor.sha,
        "skillRoots": list(vendor.skill_roots),
    }
    if payload["vendor"] != expected_vendor:
        msg = f"Vendor index metadata does not match vendors.yaml: {index_path}"
        raise ValueError(msg)
    skills = payload["skills"]
    if not isinstance(skills, list):
        msg = f"Vendor index skills must be a list: {index_path}"
        raise TypeError(msg)
    expected_skills = _validate_index_skills(skills=skills, vendor=vendor)
    if skills != expected_skills:
        msg = (
            "Vendor index skills must be sorted, unique, and root-consistent: "
            f"{index_path}"
        )
        raise ValueError(msg)


def _validate_index_skills(
    *,
    skills: list[object],
    vendor: Vendor,
) -> list[dict[str, str]]:
    """Validate baked index skill entries and return canonical ordering.

    Args:
        skills: Raw JSON ``skills`` entries.
        vendor: Vendor supplying allowed skill-root globs.

    Returns:
        Canonically sorted skill records.

    Raises:
        ValueError: If a skill entry does not meet index invariants.
        TypeError: If a skill name or path is not a string.
    """
    normalized: list[dict[str, str]] = []
    for skill in skills:
        if not isinstance(skill, dict) or set(skill) != {"name", "path"}:
            msg = "Vendor index skills must contain name/path mappings"
            raise ValueError(msg)
        name = skill["name"]
        path = skill["path"]
        if not isinstance(name, str) or not isinstance(path, str):
            msg = "Vendor index skill name and path must be strings"
            raise TypeError(msg)
        pure_path = PurePosixPath(path)
        if (
            not name
            or pure_path.name != name
            or not is_within_skill_roots(
                path=path,
                skill_roots=vendor.skill_roots,
            )
        ):
            msg = f"Vendor index skill path is outside skillRoots: {path}"
            raise ValueError(msg)
        normalized.append({"name": name, "path": path})
    if len({skill["path"] for skill in normalized}) != len(normalized):
        msg = "Vendor index skill paths must be unique"
        raise ValueError(msg)
    return sorted(normalized, key=lambda skill: skill["path"])


def render_notice(
    *, vendors: tuple[Vendor, ...], origins: frozenset[str] | None = None
) -> str:
    """Render the root NOTICE file from registry metadata.

    Args:
        vendors: Validated registry records.
        origins: Optional actual shipped origin locators for artifact notices.

    Returns:
        Markdown NOTICE text with a trailing newline.
    """
    lines = [
        "# Third-Party Notices",
        "",
        (
            "This package catalogs third-party skills at the commit pins in "
            "`ai-skills.yaml`."
        ),
        "",
        "## Vendor repositories",
        "",
    ]
    for vendor in vendors:
        if origins is not None and "github.com/" + vendor.repo not in origins:
            continue
        lines.extend(
            [
                f"- [{vendor.repo}]({vendor.homepage}) — `{vendor.license}`",
            ],
        )
        if vendor.id == "anthropics":
            lines.extend(
                [
                    "  - Anthropic document skills are source-available.",
                    "    The registry field is Apache-2.0 for this catalog.",
                ],
            )
        if vendor.id == "anthropics-claude-code":
            lines.extend(
                [
                    "  - Repository-level license is Apache-2.0; each vendored",
                    "    plugin also ships its own Apache-2.0 `LICENSE` file.",
                ],
            )
    return "\n".join(lines) + "\n"
