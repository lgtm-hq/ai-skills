"""Resource boundary and mention lint, deliberately incapable of adding edges."""

import re
from collections.abc import Mapping
from functools import partial
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.token import Token

from ai_skills_engine.artifacts.references import (
    destinations,
    resource_path,
    rewrite_fields,
)
from ai_skills_engine.artifacts.upstream_links import Upstream, classify, host_variable
from ai_skills_engine.frontmatter import split_frontmatter
from ai_skills_engine.inventory.capability import Capability
from ai_skills_engine.inventory.capability_id import CapabilityId
from ai_skills_engine.inventory.resource_id import ResourceId
from ai_skills_engine.inventory.resource_record import Resource
from ai_skills_engine.manifest.diagnostic import Diagnostic
from ai_skills_engine.registry.safe_tree import (
    _local_markdown_path,
    check_vendor_link,
    iter_markdown_destinations,
    walk_files,
)


def _prose(tokens: list[Token]) -> str:
    """Collect real prose, ignoring code fences, code spans and HTML literals.

    Args:
        tokens: Parsed CommonMark tokens.

    Returns:
        Plain prose for advisory name matching.
    """
    return " ".join(
        token.content if token.type == "text" else _prose(token.children or [])
        for token in tokens
        if token.type
        not in {"code_inline", "fence", "code_block", "html_block", "html_inline"}
    )


def _allowed(*, target: Path, source: Path, resources: tuple[Path, ...]) -> bool:
    """Check exact file/directory boundaries, not common string prefixes.

    Args:
        target: Resolved link destination.
        source: Capability source.
        resources: Explicitly referenced resource roots.

    Returns:
        Whether the target is within a payload or declared resource.
    """
    return any(
        target == root or (root.is_dir() and target.is_relative_to(root))
        for root in (source, *resources)
    )


def _check_scalar_reference(
    raw: str, *, path: Path, source: Path, resources: tuple[Path, ...]
) -> None:
    """Validate a projected scalar destination without changing source bytes.

    Args:
        raw: Parsed structural path operand.
        path: File containing the scalar.
        source: Capability boundary.
        resources: Complete declared resource closure.

    Raises:
        ValueError: For undeclared, missing or unsafe destinations.
    """
    local = resource_path(raw)
    if local is None:
        return
    target = path.parent / local
    if not target.exists() or not _allowed(
        target=target.resolve(), source=source, resources=resources
    ):
        raise ValueError("Structural field is outside closure")
    if any(item.is_symlink() for item in (target, *target.parents)):
        raise ValueError("Symlink in structural field")


def _report_upstream(
    raw: str,
    *,
    path: Path,
    label: str,
    capability: CapabilityId,
    upstream: Upstream,
    diagnostics: list[Diagnostic],
) -> None:
    """Warn about a vendor destination the build will leave as upstream wrote it.

    Args:
        raw: Parsed destination outside the payload.
        path: Vendor file containing it.
        label: Payload-relative file label.
        capability: Owning capability.
        upstream: Pinned upstream tree.
        diagnostics: Accumulator.
    """
    outcome = classify(raw, source_file=path, upstream=upstream, image=False)
    if outcome is None or outcome.rewritten:
        return
    diagnostics.append(
        Diagnostic(
            "inventory.dead-upstream-link",
            str(capability),
            f"{label}: {raw}: {outcome.reason}; left as upstream wrote it",
            warning=True,
        )
    )


def lint_inventory(
    *,
    capabilities: tuple[Capability, ...],
    sources: Mapping[CapabilityId, Path],
    resource_paths: Mapping[ResourceId, Path],
    resource_records: tuple[Resource, ...] = (),
    projected: frozenset[ResourceId] = frozenset(),
    upstreams: Mapping[CapabilityId, Upstream] | None = None,
) -> tuple[Diagnostic, ...]:
    """Report actual Markdown destinations and undeclared prose mentions.

    A vendor capability's own Markdown follows ADR 0012 section 3: a
    destination outside its payload is rewritten to the pinned upstream URL at
    build time, so it is not an error. One whose target is absent at the pin
    or above the repository root is a warning. First-party content and
    declared resources keep the strict rule.

    Args:
        capabilities: Edge-resolved immutable records.
        sources: Physical inputs used only while collecting observations.
        resource_paths: Physical resource roots by declared identity.
        resource_records: Observed resources with structural scalar declarations.
        projected: Artifact-only resources requiring a complete closure.
        upstreams: Pinned upstream trees of vendor capabilities.

    Returns:
        Error/warning observations with no implicit dependency graph changes.
    """
    diagnostics: list[Diagnostic] = []
    for capability in capabilities:
        source = sources[capability.id]
        base = source if source.is_dir() else source.parent
        resources = tuple(resource_paths[identity] for identity in capability.resources)
        for record in resource_records:
            if record.id not in projected or record.id not in capability.resources:
                continue
            original = resource_paths[record.id]
            resource_base = original if original.is_dir() else original.parent
            for file, pointer in record.resource_paths:
                path = resource_base / file
                try:
                    if file not in {str(item.path) for item in record.payload}:
                        raise ValueError("Declared structural field file is absent")

                    rewrite_fields(
                        text=path.read_text(encoding="utf-8"),
                        pointers=(pointer,),
                        markdown=path.suffix.lower() in {".md", ".markdown", ".mdc"},
                        replace=partial(
                            _check_scalar_reference,
                            path=path,
                            source=source,
                            resources=resources,
                        ),
                    )
                except (OSError, UnicodeError, ValueError, TypeError) as error:
                    diagnostics.append(
                        Diagnostic(
                            "inventory.incomplete-projection",
                            str(capability.id),
                            f"{record.id}/{file} {pointer}: {error}",
                        )
                    )
        upstream = (upstreams or {}).get(capability.id)
        markdown_files = [
            (str(item.path), base / item.path, upstream)
            for item in capability.payload
            if item.path.suffix.lower() in {".md", ".markdown", ".mdc"}
        ]
        for identity in capability.resources:
            resource = resource_paths[identity]
            files = (
                walk_files(root=resource) if resource.is_dir() else iter((resource,))
            )
            resource_base = resource if resource.is_dir() else resource.parent
            markdown_files.extend(
                (
                    f"{identity}/{path.relative_to(resource_base).as_posix()}",
                    path,
                    None,
                )
                for path in files
                if path.suffix.lower() in {".md", ".markdown", ".mdc"}
            )
        texts = []
        for label, path, pinned in sorted(
            markdown_files, key=lambda item: (item[0], item[1])
        ):
            try:
                text = split_frontmatter(path.read_text(encoding="utf-8"))[1]
            except (OSError, UnicodeError) as error:
                diagnostics.append(
                    Diagnostic(
                        "inventory.invalid-payload",
                        str(capability.id),
                        f"{label}: unreadable Markdown: {type(error).__name__}",
                    )
                )
                continue
            texts.append(text)
            raws = set(iter_markdown_destinations(text=text))
            if pinned is not None:
                # ADR 0012 covers HTML <a href> and <img src> in vendor files.
                raws.update(item.value for item in destinations(text)[0] if item.html)
            for raw in sorted(raws):
                try:
                    if pinned is not None and (
                        check_vendor_link(raw) or host_variable(raw)
                    ):
                        _report_upstream(
                            raw,
                            path=path,
                            label=label,
                            capability=capability.id,
                            upstream=pinned,
                            diagnostics=diagnostics,
                        )
                        continue
                    local = _local_markdown_path(raw_target=raw)
                    if local is None:
                        continue
                    target = (
                        pinned.root_target(local)
                        if pinned is not None and local.startswith("/")
                        else path.parent / local
                    )
                    resolved = target.resolve() if target is not None else None
                    outside = (
                        resolved is None
                        or not _allowed(
                            target=resolved, source=source, resources=resources
                        )
                        or not resolved.exists()
                    )
                    if outside and pinned is not None:
                        _report_upstream(
                            raw,
                            path=path,
                            label=label,
                            capability=capability.id,
                            upstream=pinned,
                            diagnostics=diagnostics,
                        )
                        continue
                    if outside or target is None:
                        raise ValueError(
                            "outside payload/declared resources or missing"
                        )
                    # Reject symlink traversal even if it resolves back inside.
                    for ancestor in (target, *target.parents):
                        if ancestor.is_symlink():
                            raise ValueError("symlink in resource reference")
                        if ancestor == base:
                            break
                except ValueError as error:
                    diagnostics.append(
                        Diagnostic(
                            "inventory.undeclared-resource",
                            str(capability.id),
                            f"{label}: {raw}: {error}",
                        )
                    )
        prose = _prose(MarkdownIt("commonmark").parse("\n".join(texts)))
        declared = set(capability.requires + capability.related + (capability.id,))
        for other in capabilities:
            if other.id in declared or other.id.name == capability.id.name:
                continue
            names = (other.id.name, *other.aliases)
            if any(
                re.search(rf"(?<![\w-]){re.escape(name)}(?![\w-])", prose)
                for name in names
            ):
                diagnostics.append(
                    Diagnostic(
                        "inventory.undeclared-mention",
                        str(capability.id),
                        f"Mention of {other.id} without requires/related",
                        warning=True,
                    )
                )
    return tuple(diagnostics)
