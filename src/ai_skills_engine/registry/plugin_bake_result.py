"""Result record for baking one vendor plugin slice."""

from __future__ import annotations

from dataclasses import dataclass

from ai_skills_engine.artifacts.upstream_links import FileLinks


@dataclass(frozen=True)
class PluginBakeResult:
    """Outputs recorded after one plugin slice is written.

    ``ingested_skill_md`` paths are POSIX paths relative to the vendor
    tree. ``explode_names`` are the post-rename skill directory names
    that enter the global explode namespace. ``agent_stems`` are ingested
    ``agents/*.md`` basenames without the suffix. ``links`` records each
    baked Markdown file's destinations rewritten to pinned upstream URLs or
    left and reported as dead (ADR 0012 section 3), relative to the plugin.
    """

    plugin_id: str
    version: str
    ingested_skill_md: tuple[str, ...]
    explode_names: tuple[str, ...]
    agent_stems: tuple[str, ...]
    renamed: tuple[tuple[str, str], ...]
    links: tuple[FileLinks, ...] = ()
