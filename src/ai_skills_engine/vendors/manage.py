#!/usr/bin/env python3
"""Add or update SHA-pinned vendors and refresh generated artifacts.

Usage:
    uv run python scripts/manage_vendors.py add \
        --id example --repo owner/repository \
        --sha 0123456789abcdef0123456789abcdef01234567 \
        --skill-roots skills --license MIT \
        --homepage https://github.com/owner/repository
    uv run python scripts/manage_vendors.py update --id example --sha <new-sha>
    uv run python scripts/manage_vendors.py refresh
    uv run python scripts/manage_vendors.py check
"""

from __future__ import annotations

import argparse
import stat
import sys
from pathlib import Path
from typing import Any

import yaml

import ai_skills_engine.bake.vendor_indexes as bake_vendor_indexes
import ai_skills_engine.bake.vendor_plugins as bake_vendor_plugins
from ai_skills_engine import package_sync
from ai_skills_engine.manifest import legacy, pins
from ai_skills_engine.manifest.load import load_manifest, read_document
from ai_skills_engine.manifest.transaction import (
    FileSnapshots,
    restore_files,
    snapshot_files,
)
from ai_skills_engine.paths import resolve_repo_root
from ai_skills_engine.registry.registry import load_registry

_FIELD_ORDER = (
    "id",
    "repo",
    "sha",
    "branch",
    "displayRef",
    "skillRoots",
    "plugins",
    "license",
    "homepage",
    "movedFrom",
    "retired",
)
_PLUGIN_FIELD_ORDER = (
    "id",
    "description",
    "skillsRoot",
    "skills",
    "extraSkills",
    "extraFiles",
    "renameSkills",
    "agents",
)
_DEFAULT_DISPLAY_REF = "latest"


def _author_registry(repo_root: Path) -> Path:
    """Select the manifest, retaining compatibility for unmigrated repositories.

    Args:
        repo_root: Author repository root.

    Returns:
        Authoritative declaration file.
    """
    manifest = repo_root / "ai-skills.yaml"
    return manifest if manifest.is_file() else repo_root / "vendors.yaml"


def _sync_artifacts(*, repo_root: Path, check_only: bool) -> int:
    """Render or verify the ai-skills npm package data for a repository root.

    Args:
        repo_root: Repository root containing generated sources.
        check_only: When true, report drift instead of writing files.

    Returns:
        ``0`` when synchronized (or freshly written), otherwise ``1``.
    """
    files = package_sync.rendered_files(version="0.0.0-dev", repo_root=repo_root)
    if check_only:
        return package_sync.check_rendered(files=files, repo_root=repo_root)
    package_sync.write_rendered(files=files, repo_root=repo_root)
    return 0


def _needs_quote(*, value: str) -> bool:
    """Return whether a scalar value must be double-quoted in YAML.

    Quotes are forced for values with structural YAML characters and for values
    that ``yaml.safe_load`` would coerce to a non-string (YAML 1.1 reserved
    words such as ``yes``/``no``/``null``, numbers, and date-like scalars), so a
    written value always round-trips back as the same string.

    Args:
        value: Scalar string destined for the registry document.

    Returns:
        Whether the value would be misparsed as plain YAML.
    """
    if not value or value != value.strip() or "\n" in value or "\r" in value:
        return True
    if value[0] in "!&*?|>%@`\"'#,[]{}:-":
        return True
    if ": " in value or " #" in value:
        return True
    try:
        parsed = yaml.safe_load(value)
    except yaml.YAMLError:
        return True
    return not isinstance(parsed, str) or parsed != value


def _scalar(*, value: str, quote: bool = False) -> str:
    """Render a scalar for the registry document, quoting when needed.

    Args:
        value: Scalar string value.
        quote: When true, always emit a double-quoted scalar.

    Returns:
        The serialized scalar text.
    """
    if quote or _needs_quote(value=value):
        escaped = (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )
        return f'"{escaped}"'
    return value


def _dump_registry(*, vendors: list[dict[str, Any]]) -> str:
    """Serialize vendor mappings to the canonical ``vendors.yaml`` layout.

    Only the canonical fields in ``_FIELD_ORDER`` are emitted; any other key is
    dropped. Callers must validate the registry with ``load_registry`` first
    (as ``_read_raw_registry`` does), which rejects unknown fields, so no
    intended data is lost here.

    Args:
        vendors: Ordered vendor mappings with camelCase keys.

    Returns:
        Canonical registry text with a trailing newline.
    """
    lines = ["---", "vendors:"]
    for vendor in vendors:
        emitted = False
        for field in _FIELD_ORDER:
            if field not in vendor:
                continue
            prefix = "  - " if not emitted else "    "
            emitted = True
            if field == "skillRoots":
                lines.append(f"{prefix}skillRoots:")
                lines.extend(
                    f"      - {_scalar(value=str(root))}"
                    for root in vendor["skillRoots"]
                )
                continue
            if field == "movedFrom":
                lines.append(f"{prefix}movedFrom:")
                lines.extend(
                    f"      - {_scalar(value=str(repo))}"
                    for repo in vendor["movedFrom"]
                )
                continue
            if field == "retired":
                lines.append(f"{prefix}retired:")
                lines.extend(
                    f"      {package_id}: {_scalar(value=str(reason))}"
                    for package_id, reason in vendor["retired"].items()
                )
                continue
            if field == "plugins":
                lines.extend(
                    _dump_plugins(plugins=vendor["plugins"], prefix=prefix),
                )
                continue
            lines.append(
                f"{prefix}{field}: "
                f"{_scalar(value=str(vendor[field]), quote=field == 'sha')}",
            )
    return "\n".join(lines) + "\n"


def _dump_plugins(*, plugins: object, prefix: str) -> list[str]:
    """Serialize a vendor's plugin slices.

    Args:
        plugins: Plugin mappings in source order.
        prefix: Indent prefix matching the current vendor field.

    Returns:
        YAML lines for the ``plugins`` field.

    Raises:
        TypeError: If ``plugins`` is not a list of mappings.
        ValueError: If a plugin mapping contains unknown fields.
    """
    if not isinstance(plugins, list):
        msg = "plugins must be a list"
        raise TypeError(msg)
    if not plugins:
        return [f"{prefix}plugins: []"]
    lines = [f"{prefix}plugins:"]
    for plugin in plugins:
        if not isinstance(plugin, dict):
            msg = "plugins entries must be mappings"
            raise TypeError(msg)
        lines.extend(_dump_plugin(plugin=plugin))
    return lines


def _dump_plugin(*, plugin: dict[str, Any]) -> list[str]:
    """Serialize one plugin mapping.

    Args:
        plugin: CamelCase plugin fields from ``vendors.yaml``.

    Returns:
        YAML lines for one plugin list item.

    Raises:
        ValueError: If the mapping contains keys outside ``_PLUGIN_FIELD_ORDER``.
    """
    lines: list[str] = []
    extra = set(plugin) - set(_PLUGIN_FIELD_ORDER)
    if extra:
        msg = (
            "plugin contains unknown fields: "
            f"{', '.join(sorted(str(key) for key in extra))}"
        )
        raise ValueError(msg)
    emitted = False
    for field in _PLUGIN_FIELD_ORDER:
        if field not in plugin:
            continue
        prefix = "      - " if not emitted else "        "
        emitted = True
        value = plugin[field]
        if field == "skills":
            if value == "*":
                lines.append(f'{prefix}skills: "*"')
            elif isinstance(value, list):
                lines.append(f"{prefix}skills:")
                lines.extend(
                    f"          - {_scalar(value=str(path))}" for path in value
                )
            else:
                msg = 'skills must be "*" or a list'
                raise TypeError(msg)
            continue
        if field in {"extraSkills", "extraFiles", "agents"} and isinstance(value, list):
            if not value:
                lines.append(f"{prefix}{field}: []")
                continue
            lines.append(f"{prefix}{field}:")
            lines.extend(f"          - {_scalar(value=str(item))}" for item in value)
            continue
        if field == "renameSkills" and isinstance(value, dict):
            if not value:
                lines.append(f"{prefix}renameSkills: {{}}")
                continue
            lines.append(f"{prefix}renameSkills:")
            for old, new in value.items():
                lines.append(
                    f"          {_scalar(value=str(old))}: {_scalar(value=str(new))}",
                )
            continue
        lines.append(f"{prefix}{field}: {_scalar(value=str(value))}")
    return lines


def _read_raw_registry(*, registry_path: Path) -> list[dict[str, Any]]:
    """Fail-closed validate the registry, then load mutable vendor mappings.

    The registry is first validated with ``load_registry`` so unknown top-level
    keys or unknown per-vendor fields are rejected up front rather than being
    silently discarded during re-serialization (see ``_dump_registry``).

    Args:
        registry_path: Path to the ``vendors.yaml`` registry.

    Returns:
        Vendor mappings in source order as mutable dictionaries.

    Raises:
        TypeError: If the registry or a vendor entry has an invalid type.
        ValueError: If the registry violates its schema or lacks a list.
    """
    if registry_path.name == "ai-skills.yaml":
        load_manifest(registry_path)
        return list(
            legacy.legacy_documents(read_document(registry_path))["vendors.yaml"][
                "vendors"
            ]
        )
    load_registry(registry_path=registry_path)
    data = yaml.safe_load(registry_path.read_text(encoding="utf-8"))
    if (
        not isinstance(data, dict)
        or "vendors" not in data
        or not isinstance(data["vendors"], list)
    ):
        msg = "vendors.yaml must contain a 'vendors' list"
        raise ValueError(msg)
    vendors: list[dict[str, Any]] = []
    for raw_vendor in data["vendors"]:
        if not isinstance(raw_vendor, dict):
            msg = "Each vendor must be a mapping"
            raise TypeError(msg)
        vendors.append(dict(raw_vendor))
    return vendors


def _write_registry(
    *,
    registry_path: Path,
    vendors: list[dict[str, Any]],
) -> str | None:
    """Write and re-validate the registry, restoring the original on error.

    Args:
        registry_path: Path to the ``vendors.yaml`` registry.
        vendors: Vendor mappings to serialize.

    Returns:
        The original registry text, or ``None`` when the file did not exist,
        so callers can roll back later stages (for example a failed rebake).

    Raises:
        TypeError: If the serialized registry fails type validation.
        ValueError: If the serialized registry violates its schema.
    """
    if registry_path.name == "ai-skills.yaml":
        return pins.write_vendors(registry_path, vendors)
    original = (
        registry_path.read_text(encoding="utf-8") if registry_path.is_file() else None
    )
    registry_path.write_text(_dump_registry(vendors=vendors), encoding="utf-8")
    try:
        load_registry(registry_path=registry_path)
    except (TypeError, ValueError):
        if original is not None:
            registry_path.write_text(original, encoding="utf-8")
        elif registry_path.is_file():
            registry_path.unlink()
        raise
    return original


def _generated_artifact_paths(*, repo_root: Path) -> tuple[Path, ...]:
    """Return the files and directories that ``bake`` and sync overwrite.

    Args:
        repo_root: Repository root containing generated artifacts.

    Returns:
        Paths (files or directory roots) covering every rebake/sync output.
    """
    package_root = repo_root / "npm" / "ai-skills"
    return (
        repo_root / "vendor-indexes",
        repo_root / "NOTICE.md",
        repo_root / "plugins-baked",
        package_root / "data",
        package_root / "NOTICE.md",
        package_root / "package.json",
    )


def _snapshot_artifacts(
    *,
    paths: tuple[Path, ...],
) -> tuple[dict[Path, tuple[bytes, int]], frozenset[Path]]:
    """Capture files and directories under ``paths``.

    Args:
        paths: Files or directory roots to snapshot.

    Returns:
        File contents and the set of directories that existed, including
        empty directories such as agent-only ``skills/``.
    """
    snapshot: dict[Path, tuple[bytes, int]] = {}
    directories: set[Path] = set()
    for path in paths:
        if path.is_dir():
            directories.add(path)
            for child in path.rglob("*"):
                if child.is_dir():
                    directories.add(child)
                    continue
                if child.is_file():
                    snapshot[child] = (
                        child.read_bytes(),
                        stat.S_IMODE(child.stat().st_mode),
                    )
        elif path.is_file():
            snapshot[path] = (path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return snapshot, frozenset(directories)


def _restore_artifacts(
    *,
    paths: tuple[Path, ...],
    snapshot: dict[Path, tuple[bytes, int]],
    directories: frozenset[Path],
    error: BaseException | None = None,
) -> None:
    """Restore snapshotted files and directories.

    Extra files are unlinked. Directories that did not exist in the
    snapshot are removed. Empty directories that were snapshotted are
    recreated.

    Args:
        paths: Files or directory roots covered by the snapshot.
        snapshot: Pre-change file bytes and modes from ``_snapshot_artifacts``.
        directories: Pre-change directories from ``_snapshot_artifacts``.
        error: Primary failure to annotate while attempting every restoration.
    """
    for path in paths:
        try:
            if path.is_dir():
                current = [file for file in path.rglob("*") if file.is_file()]
            elif path.is_file():
                current = [path]
            else:
                current = []
        except OSError as cleanup_error:
            _record_cleanup_error(path=path, error=error, cleanup_error=cleanup_error)
            continue
        for file in current:
            if file not in snapshot:
                try:
                    file.unlink()
                except OSError as cleanup_error:
                    _record_cleanup_error(
                        path=file, error=error, cleanup_error=cleanup_error
                    )
        try:
            if path.is_dir():
                _prune_empty_directories(root=path, keep=directories)
                if path not in directories and not any(path.iterdir()):
                    path.rmdir()
        except OSError as cleanup_error:
            _record_cleanup_error(path=path, error=error, cleanup_error=cleanup_error)
    parents = directories | {file.parent for file in snapshot}
    for directory in sorted(parents, key=lambda item: len(item.parts)):
        try:
            directory.mkdir(parents=True, exist_ok=True)
        except OSError as cleanup_error:
            _record_cleanup_error(
                path=directory, error=error, cleanup_error=cleanup_error
            )
    primary = error if error is not None else OSError("Artifact restoration failed")
    restore_files(originals=dict(snapshot), error=primary)
    if error is None and hasattr(primary, "__notes__"):
        raise primary


def _record_cleanup_error(
    *,
    path: Path,
    error: BaseException | None,
    cleanup_error: OSError,
) -> None:
    """Keep a cleanup failure on the primary error, or raise in standalone use.

    Args:
        path: Failed restoration destination.
        error: Original refresh failure, when present.
        cleanup_error: Actual filesystem failure during cleanup.
    """
    if error is None:
        raise cleanup_error
    error.add_note(
        f"Transaction cleanup failed for {path}: {cleanup_error!r}; "
        "manually restore it before retrying."
    )


def _prune_empty_directories(*, root: Path, keep: frozenset[Path]) -> None:
    """Remove empty directories under ``root`` that were not snapshotted.

    Args:
        root: Directory tree that may contain extra empty directories.
        keep: Directories that existed before the failed refresh.
    """
    directories = sorted(
        (candidate for candidate in root.rglob("*") if candidate.is_dir()),
        key=lambda candidate: len(candidate.parts),
        reverse=True,
    )
    for directory in directories:
        if directory in keep:
            continue
        if not any(directory.iterdir()):
            directory.rmdir()


def _refresh_or_restore(
    *,
    repo_root: Path,
    registry_path: Path,
    original: str | None,
    originals: FileSnapshots | None = None,
) -> None:
    """Rebake and synchronize, restoring all artifacts if that fails.

    Keeps the registry and its derived artifacts atomically consistent from the
    caller's perspective: if the rebake/sync stage raises (for example a GitHub
    fetch failure or a partial sync write), ``vendors.yaml`` and every baked
    index plus mirrored npm artifact are restored to their pre-refresh state.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
        registry_path: Path to the ``vendors.yaml`` registry.
        original: Registry text to restore on failure, or ``None`` to remove a
            newly created file.
        originals: Exact author/legacy state captured before the management edit.
    """
    if originals is None:
        originals = snapshot_files(
            (registry_path, repo_root / "bundles.yaml", repo_root / "vendors.yaml")
        )
        previous = originals[registry_path]
        originals[registry_path] = (
            (original.encode("utf-8"), previous[1] if previous is not None else 0o644)
            if original is not None
            else None
        )
    artifact_paths = _generated_artifact_paths(repo_root=repo_root)
    snapshot, directories = _snapshot_artifacts(paths=artifact_paths)
    try:
        refresh(repo_root=repo_root)
    except BaseException as error:
        restore_files(originals=originals, error=error)
        _restore_artifacts(
            paths=artifact_paths,
            snapshot=snapshot,
            directories=directories,
            error=error,
        )
        raise


def _normalize_skill_roots(*, values: list[str]) -> tuple[str, ...]:
    """Split, trim, and flatten repeated/comma-separated skill-root values.

    Supports both repeated ``--skill-roots`` flags and comma-separated values
    within a single flag (for example ``--skill-roots skills,plugins/*/skills``).

    Args:
        values: Raw ``--skill-roots`` occurrences collected by argparse.

    Returns:
        Trimmed, non-empty skill roots in the order provided.

    Raises:
        ValueError: If no non-empty skill root remains after normalization.
    """
    roots = [
        stripped
        for value in values
        for root in value.split(",")
        if (stripped := root.strip())
    ]
    if not roots:
        msg = "--skill-roots must contain at least one non-empty path"
        raise ValueError(msg)
    return tuple(roots)


def _build_vendor_mapping(
    *,
    vendor_id: str,
    repo: str,
    sha: str,
    skill_roots: tuple[str, ...],
    license_name: str,
    homepage: str,
    display_ref: str | None,
    branch: str | None = None,
) -> dict[str, Any]:
    """Build a camelCase vendor mapping from add-command arguments.

    Args:
        vendor_id: Unique vendor slug.
        repo: ``owner/name`` repository slug.
        sha: 40-character lowercase hex commit SHA.
        skill_roots: One or more skill-root paths or globs.
        license_name: SPDX or descriptive license label.
        homepage: Vendor homepage URL.
        display_ref: Consumer-facing pin, defaulting to ``latest``.
        branch: Optional upstream branch tracked by Renovate.

    Returns:
        Ordered vendor mapping ready for serialization.
    """
    return {
        "id": vendor_id,
        "repo": repo,
        "sha": sha,
        **({"branch": branch} if branch is not None else {}),
        "displayRef": display_ref if display_ref is not None else _DEFAULT_DISPLAY_REF,
        "skillRoots": list(skill_roots),
        "license": license_name,
        "homepage": homepage,
    }


def _print_summary(*, action: str, vendor_id: str) -> None:
    """Print a change summary and the required manual follow-up reminders.

    Args:
        action: Human-readable verb describing the mutation.
        vendor_id: Vendor slug that was changed.
    """
    print(f"{action} vendor '{vendor_id}' in vendors.yaml.")
    print(
        "Rebaked vendor indexes, plugin trees, and synchronized "
        "ai-skills npm package data.",
    )
    print()
    print("Manual follow-up still required (not automated):")
    print("  - Add or update the vendor bullet in README.md.")
    print("  - Record the change under the Unreleased section of CHANGELOG.md.")


def _split_yaml_value_and_comment(*, raw: str) -> tuple[str, str]:
    """Split a YAML mapping value into unquoted scalar and comment suffix.

    Args:
        raw: Text after the first ``:`` on a mapping line, without newline.

    Returns:
        Unquoted scalar and a suffix that is either empty or `` # comment``.
    """
    stripped = raw.strip()
    if stripped.startswith(('"', "'")):
        quote = stripped[0]
        end = stripped.find(quote, 1)
        if end == -1:
            return stripped.strip("\"'"), ""
        value = stripped[1:end]
        rest = stripped[end + 1 :].lstrip()
        if rest.startswith("#"):
            return value, f" {rest}"
        return value, ""
    if " #" in stripped:
        value, comment = stripped.split(" #", 1)
        return value.strip().strip("\"'"), f" #{comment}"
    return stripped.strip("\"'"), ""


def _patch_vendor_sha_text(*, text: str, vendor_id: str, sha: str) -> str:
    """Replace one vendor's ``sha`` line, leaving the rest of the file intact.

    Args:
        text: Current ``vendors.yaml`` contents.
        vendor_id: Slug of the vendor whose pin to change.
        sha: New 40-character lowercase hex commit SHA.

    Returns:
        Registry text with only that vendor's ``sha`` line updated.

    Raises:
        ValueError: If the vendor id has no ``sha`` line to patch.
    """
    lines = text.splitlines(keepends=True)
    patched: list[str] = []
    in_target = False
    replaced = False
    for line in lines:
        body = line.split("\n", 1)[0].rstrip("\r")
        if body.startswith("  - id:"):
            found_id, _comment = _split_yaml_value_and_comment(
                raw=body.split(":", 1)[1],
            )
            in_target = found_id == vendor_id and not replaced
        if in_target and body.startswith("    sha:"):
            _, comment = _split_yaml_value_and_comment(
                raw=body.split(":", 1)[1],
            )
            patched.append(f'    sha: "{sha}"{comment}{line[len(body) :]}')
            replaced = True
            in_target = False
            continue
        patched.append(line)
    if not replaced:
        msg = f"Unknown vendor id: {vendor_id}"
        raise ValueError(msg)
    return "".join(patched)


def set_sha(*, repo_root: Path, vendor_id: str, sha: str) -> None:
    """Update one vendor pin SHA without rebaking derived artifacts.

    Patches only that vendor's ``sha`` line so comments, field order, and
    sibling vendors stay as they were. ``add`` / ``update`` still rewrite
    through ``_dump_registry``.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
        vendor_id: Slug of the vendor to update.
        sha: New 40-character lowercase hex commit SHA.

    Raises:
        ValueError: If the vendor id is unknown or the SHA is invalid.
        TypeError: If the rewritten registry fails type validation.
    """
    manifest_path = repo_root / "ai-skills.yaml"
    if manifest_path.is_file():
        vendors = _read_raw_registry(registry_path=manifest_path)
        target = next((vendor for vendor in vendors if vendor["id"] == vendor_id), None)
        if target is None:
            raise ValueError(f"Unknown vendor id: {vendor_id}")
        target["sha"] = sha
        pins.write_vendors(manifest_path, vendors)
        return
    registry_path = repo_root / "vendors.yaml"
    original = registry_path.read_text(encoding="utf-8")
    vendors = _read_raw_registry(registry_path=registry_path)
    target = next(
        (vendor for vendor in vendors if vendor.get("id") == vendor_id),
        None,
    )
    if target is None:
        msg = f"Unknown vendor id: {vendor_id}"
        raise ValueError(msg)
    patched = _patch_vendor_sha_text(
        text=original,
        vendor_id=vendor_id,
        sha=sha,
    )
    registry_path.write_text(patched, encoding="utf-8")
    try:
        load_registry(registry_path=registry_path)
    except (TypeError, ValueError):
        registry_path.write_text(original, encoding="utf-8")
        raise


def refresh(*, repo_root: Path) -> None:
    """Rebake every vendor index and plugin tree, then synchronize npm data.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
    """
    if (repo_root / "ai-skills.yaml").is_file():
        legacy.write_legacy(repo_root)
    bake_vendor_indexes.bake(repo_root=repo_root)
    bake_vendor_plugins.bake(repo_root=repo_root)
    _sync_artifacts(repo_root=repo_root, check_only=False)


def check(*, repo_root: Path) -> int:
    """Verify baked indexes, local plugin trees, and npm package data.

    Plugin-tree ``--check`` is a no-op when ``plugins-baked/`` is absent
    (publish-time artifact). First-party npm sync checks always run.

    Args:
        repo_root: Repository root containing generated artifacts.

    Returns:
        ``0`` when nothing is stale, otherwise ``1``.
    """
    legacy_status = (
        legacy.write_legacy(repo_root, check=True)
        if (repo_root / "ai-skills.yaml").is_file()
        else 0
    )
    bake_status = int(bake_vendor_indexes.check(repo_root=repo_root))
    plugin_status = int(bake_vendor_plugins.check(repo_root=repo_root))
    sync_status = _sync_artifacts(repo_root=repo_root, check_only=True)
    return max(legacy_status, bake_status, plugin_status, sync_status)


def add(
    *,
    repo_root: Path,
    vendor_id: str,
    repo: str,
    sha: str,
    skill_roots: tuple[str, ...],
    license_name: str,
    homepage: str,
    display_ref: str | None,
    branch: str | None = None,
) -> None:
    """Append a new vendor to the registry, then rebake and synchronize.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
        vendor_id: Unique vendor slug.
        repo: ``owner/name`` repository slug.
        sha: 40-character lowercase hex commit SHA.
        skill_roots: One or more skill-root paths or globs.
        license_name: SPDX or descriptive license label.
        homepage: Vendor homepage URL.
        display_ref: Consumer-facing pin, defaulting to ``latest``.
        branch: Optional upstream branch tracked by Renovate.

    Raises:
        ValueError: If the vendor id already exists in the registry.
    """
    registry_path = _author_registry(repo_root)
    vendors = _read_raw_registry(registry_path=registry_path)
    if any(vendor.get("id") == vendor_id for vendor in vendors):
        msg = f"Vendor id already exists: {vendor_id}"
        raise ValueError(msg)
    vendors.append(
        _build_vendor_mapping(
            vendor_id=vendor_id,
            repo=repo,
            sha=sha,
            skill_roots=skill_roots,
            license_name=license_name,
            homepage=homepage,
            display_ref=display_ref,
            branch=branch,
        ),
    )
    originals = snapshot_files(
        (registry_path, repo_root / "bundles.yaml", repo_root / "vendors.yaml")
    )
    original = _write_registry(registry_path=registry_path, vendors=vendors)
    _refresh_or_restore(
        repo_root=repo_root,
        registry_path=registry_path,
        original=original,
        originals=originals,
    )
    _print_summary(action="Added", vendor_id=vendor_id)


def update(
    *,
    repo_root: Path,
    vendor_id: str,
    repo: str | None,
    sha: str | None,
    skill_roots: tuple[str, ...] | None,
    license_name: str | None,
    homepage: str | None,
    display_ref: str | None,
    branch: str | None = None,
    clear_branch: bool = False,
) -> None:
    """Patch provided fields on an existing vendor, then rebake and synchronize.

    Args:
        repo_root: Repository root containing ``vendors.yaml``.
        vendor_id: Slug of the vendor to update.
        repo: New ``owner/name`` slug, or ``None`` to keep the current value.
        sha: New commit SHA, or ``None`` to keep the current value.
        skill_roots: New skill-root list, or ``None`` to keep the current value.
        license_name: New license label, or ``None`` to keep the current value.
        homepage: New homepage URL, or ``None`` to keep the current value.
        display_ref: New display ref, or ``None`` to keep the current value.
        branch: New upstream branch, or ``None`` to keep the current value.
        clear_branch: Remove the branch field, restoring display-ref resolution.

    Raises:
        ValueError: If the vendor id is absent or branch edits conflict.
    """
    if clear_branch and branch is not None:
        msg = "branch and clear_branch are mutually exclusive"
        raise ValueError(msg)
    registry_path = _author_registry(repo_root)
    vendors = _read_raw_registry(registry_path=registry_path)
    target = next(
        (vendor for vendor in vendors if vendor.get("id") == vendor_id),
        None,
    )
    if target is None:
        msg = f"Unknown vendor id: {vendor_id}"
        raise ValueError(msg)
    patch: dict[str, Any] = {
        "repo": repo,
        "sha": sha,
        "branch": branch,
        "skillRoots": list(skill_roots) if skill_roots is not None else None,
        "license": license_name,
        "homepage": homepage,
        "displayRef": display_ref,
    }
    target.update(
        {field: value for field, value in patch.items() if value is not None},
    )
    if clear_branch:
        target.pop("branch", None)
    originals = snapshot_files(
        (registry_path, repo_root / "bundles.yaml", repo_root / "vendors.yaml")
    )
    original = _write_registry(registry_path=registry_path, vendors=vendors)
    _refresh_or_restore(
        repo_root=repo_root,
        registry_path=registry_path,
        original=original,
        originals=originals,
    )
    _print_summary(action="Updated", vendor_id=vendor_id)


def _add_vendor_arguments(
    *,
    parser: argparse.ArgumentParser,
    require_fields: bool,
) -> None:
    """Register shared vendor field flags on an ``add``/``update`` subparser.

    Args:
        parser: Subparser to receive the vendor field flags.
        require_fields: Whether the mutable fields are required (``add``).
    """
    parser.add_argument("--id", dest="vendor_id", required=True, help="Vendor slug")
    parser.add_argument(
        "--repo",
        required=require_fields,
        help="Vendor repository as owner/name",
    )
    parser.add_argument(
        "--sha",
        required=require_fields,
        help="40-character lowercase hex commit SHA",
    )
    branch_flags = parser.add_mutually_exclusive_group()
    branch_flags.add_argument(
        "--branch",
        help="Upstream branch tracked by Renovate (for example main)",
    )
    if not require_fields:
        branch_flags.add_argument(
            "--clear-branch",
            action="store_true",
            help="Remove branch tracking and resolve displayRef instead",
        )
    parser.add_argument(
        "--skill-roots",
        dest="skill_roots",
        action="append",
        required=require_fields,
        metavar="PATH",
        help="Skill-root path or glob (repeatable or comma-separated)",
    )
    parser.add_argument(
        "--license",
        dest="license_name",
        required=require_fields,
        help="License label",
    )
    parser.add_argument(
        "--homepage",
        required=require_fields,
        help="Vendor homepage URL",
    )
    parser.add_argument(
        "--display-ref",
        dest="display_ref",
        default=None,
        help="Consumer-facing pin (default: latest on add)",
    )


def _build_parser() -> argparse.ArgumentParser:
    """Construct the argument parser with add/update/refresh/check commands.

    Returns:
        Configured argument parser.
    """
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--repo-root",
        type=Path,
        default=None,
        help="Repository root override (default: discover from current directory)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    add_parser = subparsers.add_parser(
        "add",
        parents=[common],
        help="Append a vendor, then rebake and synchronize",
    )
    _add_vendor_arguments(parser=add_parser, require_fields=True)
    update_parser = subparsers.add_parser(
        "update",
        parents=[common],
        help="Patch an existing vendor, then rebake and synchronize",
    )
    _add_vendor_arguments(parser=update_parser, require_fields=False)
    subparsers.add_parser(
        "refresh",
        parents=[common],
        help=(
            "Rebake indexes and plugin trees, then synchronize npm data "
            "(no YAML changes)"
        ),
    )
    subparsers.add_parser(
        "check",
        parents=[common],
        help="Verify baked indexes, local plugin trees, and npm data",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch a vendor management command.

    Args:
        argv: CLI arguments, defaulting to process arguments.

    Returns:
        Process exit code.
    """
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = resolve_repo_root(override=args.repo_root, parser=parser)
    try:
        if args.command == "add":
            add(
                repo_root=repo_root,
                vendor_id=args.vendor_id,
                repo=args.repo,
                sha=args.sha,
                skill_roots=_normalize_skill_roots(values=args.skill_roots),
                license_name=args.license_name,
                homepage=args.homepage,
                display_ref=args.display_ref,
                branch=args.branch,
            )
            return 0
        if args.command == "update":
            update(
                repo_root=repo_root,
                vendor_id=args.vendor_id,
                repo=args.repo,
                sha=args.sha,
                skill_roots=(
                    _normalize_skill_roots(values=args.skill_roots)
                    if args.skill_roots is not None
                    else None
                ),
                license_name=args.license_name,
                homepage=args.homepage,
                display_ref=args.display_ref,
                branch=args.branch,
                clear_branch=args.clear_branch,
            )
            return 0
        if args.command == "refresh":
            refresh(repo_root=repo_root)
            return 0
        return check(repo_root=repo_root)
    except (OSError, RuntimeError, TypeError, ValueError, yaml.YAMLError) as error:
        print(error, file=sys.stderr)
        for note in getattr(error, "__notes__", ()):
            print(note, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
