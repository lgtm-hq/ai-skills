"""Coverage and global-namespace collision reports for vendor bake."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from ai_skills_engine.artifacts.upstream_links import (
    flatten_links,
    render_link_sections,
    sort_links,
)
from ai_skills_engine.registry.exclusions import SKILL_MARKER, exclusion_for
from ai_skills_engine.registry.ingest_checks import safe_diagnostic
from ai_skills_engine.registry.plugin_bake_result import PluginBakeResult
from ai_skills_engine.registry.report_text import code_span, inline_text
from ai_skills_engine.registry.vendor import Vendor

_GENERATED_HEADING = "do not edit — regenerate via scripts/bake_vendor_plugins.py"


def render_coverage_report(
    *,
    vendors: tuple[Vendor, ...],
    skipped_by_vendor: dict[str, tuple[str, ...]],
    ingested_counts: dict[str, int],
    unusable_by_vendor: Mapping[str, Mapping[str, str]] | None = None,
    fetched_vendors: frozenset[str],
    collisions: tuple[str, ...],
    upstream_section: tuple[str, ...] = (),
    agent_collisions: tuple[str, ...],
    explode_name_count: int,
    ingest_checks: dict[str, object] | None = None,
    links: Mapping[str, list[dict[str, Any]]] | None = None,
) -> str:
    """Render the committed coverage / collision report.

    Args:
        vendors: Registry vendors in source order.
        skipped_by_vendor: Un-ingested ``SKILL.md`` paths per vendor id.
        ingested_counts: Ingested ``SKILL.md`` counts per vendor id.
        unusable_by_vendor: Discovered ``SKILL.md`` paths skipped as unusable,
            with the reason, per vendor id.
        fetched_vendors: Vendor ids whose trees were materialized.
        collisions: Skill explode-name collision lines.
        upstream_section: Rendered "Not yet deliverable" lines (hooks, MCP).
        agent_collisions: Agent-stem collision lines.
        explode_name_count: Unique baked skill names when clean.
        ingest_checks: Fresh content scan and effective consumer policy.
        links: Plugin ID to serialized per-file link records (ADR 0012).

    Returns:
        Markdown text with a trailing newline.
    """
    lines = [
        f"<!-- {_GENERATED_HEADING} -->",
        "",
        "# Vendor plugin bake coverage",
        "",
    ]
    if not any(vendor.plugins for vendor in vendors):
        lines.extend(
            [
                "No plugin slices are declared in `vendors.yaml`.",
                "Vendor trees were not fetched.",
                "Filling the five registered vendors is a separate issue.",
                "",
            ],
        )
    not_delivered: list[str] = []
    for vendor in vendors:
        if not vendor.plugins:
            lines.append(
                f"- `{vendor.id}`: index-only (no plugin slices declared).",
            )
            continue
        if vendor.id not in fetched_vendors:
            lines.append(f"- `{vendor.id}`: plugin slices declared but tree missing.")
            continue
        ingested = ingested_counts.get(vendor.id, 0)
        skipped = skipped_by_vendor.get(vendor.id, ())
        lines.append(
            f"- `{vendor.id}`: {ingested} ingested, {len(skipped)} SKILL.md skipped.",
        )
        not_delivered.extend(
            _not_delivered(
                vendor=vendor,
                skipped=skipped,
                unusable=(unusable_by_vendor or {}).get(vendor.id, {}),
            )
        )
    lines.extend(["", "## Not delivered", ""])
    lines.extend(
        [
            "Every `SKILL.md` in a fetched vendor tree that no plugin delivers,",
            "and why (ADR 0012).",
            "",
            *(not_delivered or ["None."]),
        ]
    )
    lines.extend(["", "## Ingest checks", ""])
    lines.extend(
        [
            "Tripwire checks do not establish vendor trust.",
            "",
            "```json",
            json.dumps(ingest_checks or {}, indent=2, ensure_ascii=False),
            "```",
            "",
        ]
    )
    lines.append("")
    lines.extend(
        render_link_sections(
            sort_links(
                record
                for plugin_id, records in sorted((links or {}).items())
                for record in flatten_links(plugin_id, records)
            ),
            level="##",
        )
    )
    lines.extend(["", "## Collision report", ""])
    if collisions or agent_collisions:
        lines.append(
            "Unresolved catalog-vs-catalog collisions (ADR-0005 class 2).",
        )
        lines.extend(f"- {line}" for line in collisions)
        lines.extend(f"- {line}" for line in agent_collisions)
    else:
        lines.append(
            f"Global namespace clean ({explode_name_count} unique skill names).",
        )
    lines.extend(upstream_section)
    lines.append("")
    return safe_diagnostic("\n".join(lines))


def _not_delivered(
    *, vendor: Vendor, skipped: tuple[str, ...], unusable: Mapping[str, str]
) -> list[str]:
    """Explain each skipped ``SKILL.md`` of one vendor.

    Args:
        vendor: Registry vendor with its path exclusions.
        skipped: Un-ingested ``SKILL.md`` paths.
        unusable: Discovered paths skipped for unusable frontmatter.

    Returns:
        One bullet per path: excluded with its reason, skipped as unusable,
        or not declared by any plugin slice.
    """
    lines = []
    rules = {rule.path: rule for rule in vendor.exclude}
    for seed, path in vendor.security:
        rule = rules[seed]
        lines.append(
            f"- {code_span(vendor.id)}: SECURITY EXCLUDED {code_span(path)} by "
            f"{code_span(seed)} ({rule.cause}): {inline_text(rule.reason)}"
        )
    for path in skipped:
        directory = PurePosixPath(path).parent.as_posix()
        if directory in vendor.blocked:
            continue
        match = exclusion_for(
            path=directory, exclusions=vendor.exclude, marker=SKILL_MARKER
        )
        if match is not None:
            lines.append(
                f"- {code_span(vendor.id)}: EXCLUDED {code_span(directory)} by "
                f"{code_span(match.path)}: {inline_text(match.reason)}"
            )
        else:
            cause = unusable.get(path, "not declared")
            lines.append(
                f"- {code_span(vendor.id)}: SKIPPED {code_span(path)}: "
                f"{inline_text(cause)}"
            )
    return lines


def collect_skill_collisions(
    *,
    results: tuple[PluginBakeResult, ...],
    first_party_names: frozenset[str],
) -> tuple[str, ...]:
    """Return skill explode-name collisions across plugins and first-party.

    Args:
        results: Baked plugin results.
        first_party_names: First-party ``skills/`` directory names.

    Returns:
        Stable collision lines. Empty when the namespace is clean.
    """
    owners: dict[str, list[str]] = defaultdict(list)
    for result in results:
        for name in result.explode_names:
            owners[name].append(result.plugin_id)
    lines: list[str] = []
    for name in sorted(owners):
        plugins = owners[name]
        if len(plugins) > 1:
            joined = ", ".join(plugins)
            lines.append(f"COLLIDES '{name}': {joined}")
        if name in first_party_names:
            joined = ", ".join(plugins)
            lines.append(
                f"COLLIDES '{name}': first-party skills/{name} vs {joined}",
            )
    return tuple(lines)


def collect_agent_collisions(
    *,
    results: tuple[PluginBakeResult, ...],
) -> tuple[str, ...]:
    """Return agent-stem collisions across baked plugins.

    Args:
        results: Baked plugin results.

    Returns:
        Stable collision lines. Empty when agent names are unique.
    """
    owners: dict[str, list[str]] = defaultdict(list)
    for result in results:
        for stem in result.agent_stems:
            owners[stem].append(result.plugin_id)
    return tuple(
        f"COLLIDES agent '{stem}': {', '.join(plugins)}"
        for stem, plugins in sorted(owners.items())
        if len(plugins) > 1
    )


def collision_error_message(
    *,
    skill_collisions: tuple[str, ...],
    agent_collisions: tuple[str, ...],
) -> str:
    """Build the fail-closed error for unresolved namespace collisions.

    Args:
        skill_collisions: Skill explode-name collision lines.
        agent_collisions: Agent-stem collision lines.

    Returns:
        Multi-line error message.
    """
    if skill_collisions:
        header = (
            "COLLISION REPORT: catalog plugins share explode names. "
            "Declare renameSkills (or slice one side out) in vendors.yaml."
        )
    else:
        header = (
            "COLLISION REPORT: catalog plugins share agent stems. "
            "Slice agents or change a stem in vendors.yaml."
        )
    return "\n".join((header, *skill_collisions, *agent_collisions))
