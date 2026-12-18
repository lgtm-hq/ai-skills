"""Undelivered vendor hooks and MCP servers in the bake coverage report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

import ai_skills_engine.bake.vendor_plugins as bake_vendor_plugins
from ai_skills_engine.registry.registry import load_registry
from ai_skills_engine.registry.upstream_surfaces import (
    SurfaceKind,
    UpstreamSurface,
    find_upstream_surfaces,
    render_upstream_surfaces,
    surfaces_from_json,
    surfaces_to_json,
)

_SHA = "0123456789abcdef0123456789abcdef01234567"

# The two hooks caveman's Claude plugin manifest declares at its current pin.
_CAVEMAN_STYLE_MANIFEST = {
    "name": "example",
    "hooks": {
        "SessionStart": [
            {"hooks": [{"type": "command", "command": "node src/hooks/start.js"}]}
        ],
        "UserPromptSubmit": [
            {"hooks": [{"type": "command", "command": "node src/hooks/track.js"}]}
        ],
    },
}


def _write(path: Path, data: object) -> None:
    """Write JSON or raw text, creating parent directories.

    Args:
        path: Destination file.
        data: JSON value, or text written as is.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = data if isinstance(data, str) else json.dumps(data)
    path.write_text(text, encoding="utf-8")


def _vendor(*, tmp_path: Path, skills_root: str = "skills") -> Path:
    """Create a vendor tree with one skill and one agent under ``skills_root``.

    Args:
        tmp_path: Pytest temporary directory.
        skills_root: Declared ``skillsRoot``.

    Returns:
        Vendor tree root.
    """
    root = tmp_path / "vendor-src"
    _write(
        root / skills_root / "alpha" / "SKILL.md",
        "---\nname: alpha\ndescription: Alpha skill.\n---\n",
    )
    _write(root / "agents" / "helper.md", "# helper\n")
    return root


def _registry(*, repo_root: Path, skills_root: str = "skills") -> None:
    """Write a one-vendor registry whose slice declares one agent.

    Args:
        repo_root: Isolated repository root.
        skills_root: Declared ``skillsRoot``.
    """
    _write(
        repo_root / "vendors.yaml",
        "---\n"
        "vendors:\n"
        "  - id: example-vendor\n"
        "    repo: owner/example\n"
        f'    sha: "{_SHA}"\n'
        "    displayRef: latest\n"
        "    skillRoots:\n"
        "      - skills\n"
        "    plugins:\n"
        "      - id: example-plugin\n"
        "        description: Example vendor plugin.\n"
        f"        skillsRoot: {skills_root}\n"
        '        skills: "*"\n'
        "        agents:\n"
        "          - helper\n"
        "    license: MIT\n"
        "    homepage: https://github.com/owner/example\n",
    )
    _write(
        repo_root / "bundles.yaml",
        "---\ngroups:\n  git-pr:\n    id: git-pr\n    name: Git\n"
        "    description: First-party plugin.\n    skills:\n      - branch\n",
    )


def _find(*, repo_root: Path, vendor_root: Path) -> tuple[UpstreamSurface, ...]:
    """Run detection for the only registry vendor.

    Args:
        repo_root: Repository root with ``vendors.yaml``.
        vendor_root: Vendor tree.

    Returns:
        Detected surfaces.
    """
    (vendor,) = load_registry(registry_path=repo_root / "vendors.yaml")
    return find_upstream_surfaces(vendor=vendor, vendor_root=vendor_root)


def test_inline_manifest_hooks_are_listed_by_event(tmp_path: Path) -> None:
    """Hooks declared inline in a Claude plugin manifest are named by event."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", _CAVEMAN_STYLE_MANIFEST)
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that([(item.kind, item.name) for item in surfaces]).is_equal_to(
        [(SurfaceKind.HOOK, "SessionStart"), (SurfaceKind.HOOK, "UserPromptSubmit")]
    )
    assert_that({item.path for item in surfaces}).is_equal_to(
        {".claude-plugin/plugin.json"}
    )


def test_default_and_referenced_files_are_read_from_the_slice_root(
    tmp_path: Path,
) -> None:
    """A nested plugin root's default and referenced declarations are found."""
    vendor_root = _vendor(tmp_path=tmp_path, skills_root="plugins/tool/skills")
    plugin = vendor_root / "plugins" / "tool"
    _write(
        plugin / ".codex-plugin" / "plugin.json",
        {"hooks": "./extra/hooks.json", "mcpServers": {"inline": {"command": "x"}}},
    )
    _write(
        plugin / "hooks" / "hooks.json",
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}},
    )
    _write(plugin / "extra" / "hooks.json", {"hooks": {"Stop": [{"hooks": []}]}})
    _write(plugin / ".mcp.json", {"mcpServers": {"github": {"command": "gh"}}})
    # The vendor root is not a slice root here, so its declarations are ignored.
    _write(vendor_root / ".mcp.json", {"mcpServers": {"outside": {}}})
    _registry(repo_root=tmp_path, skills_root="plugins/tool/skills")

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that([item.to_json() for item in surfaces]).is_equal_to(
        [
            {
                "path": "plugins/tool/.codex-plugin/plugin.json",
                "kind": "mcp_server",
                "name": "inline",
                "matcher": "",
            },
            {
                "path": "plugins/tool/.mcp.json",
                "kind": "mcp_server",
                "name": "github",
                "matcher": "",
            },
            {
                "path": "plugins/tool/extra/hooks.json",
                "kind": "hook",
                "name": "Stop",
                "matcher": "",
            },
            {
                "path": "plugins/tool/hooks/hooks.json",
                "kind": "hook",
                "name": "PreToolUse",
                "matcher": "Bash",
            },
        ]
    )


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        pytest.param("{not json", ".claude-plugin/plugin.json", id="manifest"),
        pytest.param(["list"], ".claude-plugin/plugin.json", id="manifest-shape"),
        pytest.param(
            {"hooks": {"Stop": "x"}}, ".claude-plugin/plugin.json", id="event"
        ),
    ],
)
def test_unreadable_declarations_are_reported_not_dropped(
    tmp_path: Path, manifest: object, expected: str
) -> None:
    """A declaration that cannot be read is listed with its own reason."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", manifest)
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (UpstreamSurface(path=expected, kind=SurfaceKind.UNREADABLE),)
    )


def test_escaping_reference_is_never_followed(tmp_path: Path) -> None:
    """A manifest path that leaves the vendor tree reads nothing."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(tmp_path / "secret.json", {"hooks": {"Stop": [{"hooks": []}]}})
    _write(
        vendor_root / ".claude-plugin" / "plugin.json",
        {"hooks": ["../../secret.json", "/etc/hooks.json"]},
    )
    _registry(repo_root=tmp_path)

    assert_that(_find(repo_root=tmp_path, vendor_root=vendor_root)).is_empty()


def test_render_names_each_surface_with_its_reason() -> None:
    """Each bullet says present upstream, not yet deliverable, and why."""
    lines = render_upstream_surfaces(
        surfaces={
            "caveman": (
                UpstreamSurface(
                    path=".claude-plugin/plugin.json",
                    kind=SurfaceKind.HOOK,
                    name="SessionStart",
                ),
                UpstreamSurface(
                    path=".mcp.json", kind=SurfaceKind.MCP_SERVER, name="github"
                ),
            )
        }
    )

    assert_that(lines).contains("## Not yet deliverable")
    assert_that(lines[-2]).starts_with(
        "- `caveman`: hook `SessionStart` in `.claude-plugin/plugin.json`: "
        "lifecycle role, present upstream, not yet deliverable"
    )
    assert_that(lines[-1]).contains("MCP server `github`", "integration role")
    assert_that(render_upstream_surfaces(surfaces={})[-1]).is_equal_to("None.")


def test_surfaces_round_trip_and_reject_forged_shapes() -> None:
    """Lock records parse back exactly and fail closed otherwise."""
    surfaces = {
        "caveman": (
            UpstreamSurface(
                path="hooks/hooks.json",
                kind=SurfaceKind.HOOK,
                name="Stop",
                matcher="Bash",
            ),
        )
    }
    recorded = surfaces_to_json(surfaces=surfaces)

    assert_that(
        surfaces_from_json(value=recorded, fetched_vendors=frozenset({"caveman"}))
    ).is_equal_to(surfaces)
    assert_that(surfaces_from_json).raises(ValueError).when_called_with(
        value=recorded, fetched_vendors=frozenset()
    )
    forged = {"caveman": [{**recorded["caveman"][0], "kind": "binary"}]}
    assert_that(surfaces_from_json).raises(ValueError).when_called_with(
        value=forged, fetched_vendors=frozenset({"caveman"})
    )
    assert_that(surfaces_from_json).raises(TypeError).when_called_with(
        value={"caveman": "x"}, fetched_vendors=frozenset({"caveman"})
    )


def test_bake_reports_hooks_and_delivers_agents(tmp_path: Path) -> None:
    """The baked plugin carries the agent; its hooks appear in COVERAGE.md."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", _CAVEMAN_STYLE_MANIFEST)
    _registry(repo_root=tmp_path)

    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )

    baked = tmp_path / "plugins-baked"
    assert_that((baked / "example-plugin" / "agents" / "helper.md").is_file()).is_true()
    assert_that((baked / "example-plugin" / "hooks").exists()).is_false()
    coverage = (baked / "COVERAGE.md").read_text(encoding="utf-8")
    assert_that(coverage).contains(
        "- `example-vendor`: hook `SessionStart` in `.claude-plugin/plugin.json`: "
        "lifecycle role, present upstream, not yet deliverable",
        "- `example-vendor`: hook `UserPromptSubmit` in",
    )
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(0)


def test_check_rejects_dropped_or_missing_upstream_surfaces(tmp_path: Path) -> None:
    """Hooks dropped from the lock, or a lock without the field, fail --check."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", _CAVEMAN_STYLE_MANIFEST)
    _registry(repo_root=tmp_path)
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )
    lock_path = tmp_path / "plugins-baked" / "BAKE.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))

    lock["coverageInputs"]["upstreamSurfaces"] = {}
    lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(1)

    del lock["coverageInputs"]["upstreamSurfaces"]
    lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(1)
