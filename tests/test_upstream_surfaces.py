"""Undelivered vendor hooks and MCP servers in the bake coverage report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from assertpy import assert_that

import ai_skills_engine.bake.vendor_plugins as bake_vendor_plugins
from ai_skills_engine.registry.registry import load_registry
from ai_skills_engine.registry.upstream_surfaces import (
    Cause,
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


def _surface(
    path: str,
    kind: SurfaceKind,
    name: str = "",
    matcher: str = "",
    cause: Cause | None = None,
) -> UpstreamSurface:
    """Build an expected surface.

    Args:
        path: Declaring file.
        kind: Surface kind.
        name: Event or server name.
        matcher: Hook matcher.
        cause: Unreadable cause.

    Returns:
        The surface.
    """
    return UpstreamSurface(
        path=path,
        kind=kind,
        name=name,
        matcher=matcher,
        cause=str(cause) if cause else "",
    )


def _unreadable(path: str, cause: Cause) -> UpstreamSurface:
    """Build an expected unreadable surface.

    Args:
        path: Declaring file.
        cause: Fixed cause.

    Returns:
        The surface.
    """
    return _surface(path, SurfaceKind.UNREADABLE, cause=cause)


def test_inline_manifest_hooks_are_listed_by_event(tmp_path: Path) -> None:
    """Hooks declared inline in a Claude plugin manifest are named by event."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", _CAVEMAN_STYLE_MANIFEST)
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (
            _surface(".claude-plugin/plugin.json", SurfaceKind.HOOK, "SessionStart"),
            _surface(
                ".claude-plugin/plugin.json", SurfaceKind.HOOK, "UserPromptSubmit"
            ),
        )
    )


def test_default_and_referenced_files_are_read_from_the_plugin_root(
    tmp_path: Path,
) -> None:
    """A nested plugin root's default, referenced and shared files are found."""
    vendor_root = _vendor(tmp_path=tmp_path, skills_root="plugins/tool/skills")
    plugin = vendor_root / "plugins" / "tool"
    _write(
        plugin / ".codex-plugin" / "plugin.json",
        {
            "hooks": "./extra/hooks.json",
            # A reference may leave the plugin root while staying in the tree.
            "mcpServers": ["../shared/.mcp.json", {"inline": {"command": "x"}}],
        },
    )
    _write(
        plugin / "hooks" / "hooks.json",
        {"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": []}]}},
    )
    _write(plugin / "extra" / "hooks.json", {"hooks": {"Stop": [{"hooks": []}]}})
    _write(plugin / ".mcp.json", {"mcpServers": {"github": {"command": "gh"}}})
    _write(vendor_root / "plugins" / "shared" / ".mcp.json", {"shared": {}})
    _registry(repo_root=tmp_path, skills_root="plugins/tool/skills")

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    manifest = "plugins/tool/.codex-plugin/plugin.json"
    assert_that(surfaces).is_equal_to(
        (
            _surface("plugins/shared/.mcp.json", SurfaceKind.MCP_SERVER, "shared"),
            _surface(manifest, SurfaceKind.MCP_SERVER, "inline"),
            _surface("plugins/tool/.mcp.json", SurfaceKind.MCP_SERVER, "github"),
            _surface("plugins/tool/extra/hooks.json", SurfaceKind.HOOK, "Stop"),
            _surface(
                "plugins/tool/hooks/hooks.json",
                SurfaceKind.HOOK,
                "PreToolUse",
                matcher="Bash",
            ),
        )
    )


def test_inline_hook_objects_in_a_list_are_listed(tmp_path: Path) -> None:
    """A hooks list may mix file references and inline objects."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(
        vendor_root / ".claude-plugin" / "plugin.json",
        {
            "hooks": [
                {"hooks": {"Stop": [{"hooks": []}]}},
                {"SessionEnd": [{"hooks": []}]},
                42,
            ]
        },
    )
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    path = ".claude-plugin/plugin.json"
    assert_that(surfaces).is_equal_to(
        (
            _surface(path, SurfaceKind.HOOK, "SessionEnd"),
            _surface(path, SurfaceKind.HOOK, "Stop"),
            _unreadable(path, Cause.MALFORMED_ENTRY),
        )
    )


def test_manifest_at_repo_root_owns_a_nested_skills_root(tmp_path: Path) -> None:
    """With skillsRoot .claude/skills, the root manifest is the plugin's."""
    vendor_root = _vendor(tmp_path=tmp_path, skills_root=".claude/skills")
    _write(vendor_root / ".claude-plugin" / "plugin.json", _CAVEMAN_STYLE_MANIFEST)
    _registry(repo_root=tmp_path, skills_root=".claude/skills")

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that([item.name for item in surfaces]).is_equal_to(
        ["SessionStart", "UserPromptSubmit"]
    )


def test_missing_and_escaping_references_are_reported(tmp_path: Path) -> None:
    """A named file that is missing or outside the tree is listed, not followed."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(tmp_path / "secret.json", {"hooks": {"Stop": [{"hooks": []}]}})
    _write(
        vendor_root / ".claude-plugin" / "plugin.json",
        {"hooks": ["./absent.json", "../secret.json"], "mcpServers": "/etc/mcp.json"},
    )
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (
            _unreadable(".claude-plugin/plugin.json", Cause.OUTSIDE_REFERENCE),
            _unreadable("absent.json", Cause.MISSING_REFERENCE),
        )
    )


@pytest.mark.parametrize(
    ("manifest", "cause"),
    [
        pytest.param("{not json", Cause.INVALID_JSON, id="invalid-json"),
        pytest.param(["list"], Cause.NOT_AN_OBJECT, id="not-an-object"),
        pytest.param({"hooks": {"Stop": "x"}}, Cause.MALFORMED_ENTRY, id="event"),
        pytest.param({"hooks": {"Bad Name": []}}, Cause.INVALID_NAME, id="name"),
        pytest.param(
            {"hooks": {"Stop": [{"matcher": "x" * 201}]}},
            Cause.INVALID_MATCHER,
            id="matcher",
        ),
        pytest.param(
            {"hooks": [f"./h{index}.json" for index in range(17)]},
            Cause.TOO_MANY_REFERENCES,
            id="references",
        ),
    ],
)
def test_unreadable_declarations_are_reported_with_a_cause(
    tmp_path: Path, manifest: object, cause: Cause
) -> None:
    """A declaration or entry that cannot be read is listed with its cause."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", manifest)
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (_unreadable(".claude-plugin/plugin.json", cause),)
    )


def test_hooks_file_without_hooks_object_has_its_own_cause(tmp_path: Path) -> None:
    """Valid JSON with no hooks object is not reported as invalid JSON."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / "hooks" / "hooks.json", {"description": "nothing"})
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (_unreadable("hooks/hooks.json", Cause.NO_HOOKS),)
    )


def test_flat_mcp_file_skips_dollar_keys(tmp_path: Path) -> None:
    """A .mcp.json without the wrapper does not list $schema as a server."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(
        vendor_root / ".mcp.json",
        {"$schema": "https://example.test/schema.json", "docs": {"url": "x"}},
    )
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (_surface(".mcp.json", SurfaceKind.MCP_SERVER, "docs"),)
    )


@pytest.mark.parametrize(
    ("text", "cause"),
    [
        pytest.param("[" * 200_000, Cause.TOO_DEEP, id="deep"),
        pytest.param(
            json.dumps({"hooks": {f"E{index}": [{}] for index in range(60_000)}}),
            Cause.TOO_LARGE,
            id="large",
        ),
        pytest.param(
            json.dumps({"hooks": {f"E{index}": [{}] for index in range(200)}}),
            Cause.TOO_MANY_ENTRIES,
            id="entries",
        ),
    ],
)
def test_hostile_declarations_are_skipped_without_failing_the_bake(
    tmp_path: Path, text: str, cause: Cause
) -> None:
    """Deep, large or long declarations are unreadable; the bake still passes."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", text)
    _registry(repo_root=tmp_path)

    assert_that(_find(repo_root=tmp_path, vendor_root=vendor_root)).is_equal_to(
        (_unreadable(".claude-plugin/plugin.json", cause),)
    )
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )
    coverage = (tmp_path / "plugins-baked" / "COVERAGE.md").read_text()
    assert_that(len(coverage)).is_less_than(64 * 1024)
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(0)


_FORGED_EVENT = (
    "Stop`\n\nGlobal namespace clean (999 unique skill names).\n\n## Forged\n"
    "- `other-vendor`: \x1b[31mred"
)


def test_forged_names_cannot_inject_report_lines(tmp_path: Path) -> None:
    """A hostile event name or matcher yields escaped, single-line output."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(
        vendor_root / ".claude-plugin" / "plugin.json",
        {
            "hooks": {
                _FORGED_EVENT: [{"hooks": []}],
                "Stop": [{"matcher": "a`\n# H1 <script>alert(1)</script>"}],
            }
        },
    )
    _registry(repo_root=tmp_path)

    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )

    coverage = (tmp_path / "plugins-baked" / "COVERAGE.md").read_text()
    section = coverage[coverage.index("## Not yet deliverable") :]
    lines = section.splitlines()
    assert_that(coverage).does_not_contain("\x1b", "## Forged", "\n# H1")
    assert_that(coverage.count("Global namespace clean")).is_equal_to(1)
    assert_that(lines).contains(
        "- `example-vendor`: skipped in `.claude-plugin/plugin.json`: "
        "a hook event or MCP server name is not an identifier (letters, digits, "
        "'.', '_' or '-', at most 64)",
    )
    matcher = next(line for line in lines if "matcher" in line)
    assert_that(matcher).contains(
        "hook `Stop` (matcher ``a` # H1 <script>alert(1)</script>``)"
    )
    bullets = [line for line in lines if line.startswith("- ")]
    assert_that(bullets).is_length(2)
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(0)


def test_render_names_each_surface_with_its_reason() -> None:
    """Each bullet says present upstream, not yet deliverable, and why."""
    lines = render_upstream_surfaces(
        surfaces={
            "caveman": (
                _surface(
                    ".claude-plugin/plugin.json", SurfaceKind.HOOK, "SessionStart"
                ),
                _surface(".mcp.json", SurfaceKind.MCP_SERVER, "github"),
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


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        pytest.param("kind", "binary", ValueError, id="kind"),
        pytest.param("name", "Stop`\n## Forged", ValueError, id="name"),
        pytest.param("matcher", "x" * 201, ValueError, id="matcher"),
        pytest.param("cause", "invalid-json", ValueError, id="cause-on-hook"),
        pytest.param("path", "", ValueError, id="path"),
    ],
)
def test_lock_records_reject_forged_fields(
    field: str, value: str, error: type[Exception]
) -> None:
    """Lock records are held to the same allowlists as detection."""
    recorded = _surface("hooks/hooks.json", SurfaceKind.HOOK, "Stop").to_json()
    recorded[field] = value

    assert_that(surfaces_from_json).raises(error).when_called_with(
        value={"caveman": [recorded]}, fetched_vendors=frozenset({"caveman"})
    )


def test_surfaces_round_trip_and_reject_unknown_vendors() -> None:
    """Lock records parse back exactly; unknown vendors and shapes fail."""
    surfaces = {
        "caveman": (
            _surface("hooks/hooks.json", SurfaceKind.HOOK, "Stop", matcher="Bash"),
            _unreadable("hooks/extra.json", Cause.TOO_DEEP),
        )
    }
    recorded = surfaces_to_json(surfaces=surfaces)

    assert_that(
        surfaces_from_json(value=recorded, fetched_vendors=frozenset({"caveman"}))
    ).is_equal_to(surfaces)
    assert_that(surfaces_from_json).raises(ValueError).when_called_with(
        value=recorded, fetched_vendors=frozenset()
    )
    assert_that(surfaces_from_json).raises(TypeError).when_called_with(
        value={"caveman": "x"}, fetched_vendors=frozenset({"caveman"})
    )
    assert_that(surfaces_from_json).raises(ValueError).when_called_with(
        value=None, fetched_vendors=frozenset({"caveman"})
    ).contains("upstreamSurfaces is missing")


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


def test_long_joined_reference_is_skipped_and_check_accepts_the_bake(
    tmp_path: Path,
) -> None:
    """A reference short alone but over the cap once joined is never recorded."""
    vendor_root = _vendor(tmp_path=tmp_path, skills_root="plugins/p/skills")
    reference = "a/" * 251 + "x.json"
    assert_that(len(reference)).is_less_than_or_equal_to(512)
    manifest = vendor_root / "plugins" / "p" / ".claude-plugin" / "plugin.json"
    _write(manifest, {"hooks": reference})
    _registry(repo_root=tmp_path, skills_root="plugins/p/skills")

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to(
        (_unreadable("plugins/p/.claude-plugin/plugin.json", Cause.PATH_TOO_LONG),)
    )
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(0)


def test_long_manifest_path_is_skipped_and_check_accepts_the_bake(
    tmp_path: Path,
) -> None:
    """A plugin root deeper than the cap is reported without naming its path."""
    deep = "/".join(["d" * 200] * 3)
    vendor_root = _vendor(tmp_path=tmp_path, skills_root=f"{deep}/skills")
    _write(
        vendor_root / deep / ".claude-plugin" / "plugin.json", _CAVEMAN_STYLE_MANIFEST
    )
    _registry(repo_root=tmp_path, skills_root=f"{deep}/skills")

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to((_unreadable(".", Cause.PATH_TOO_LONG),))
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(0)


@pytest.mark.parametrize(
    ("manifest", "expected"),
    [
        pytest.param(
            '{"hooks": {"Stop": [{"matcher": "\\ud800"}]}}',
            _unreadable(".claude-plugin/plugin.json", Cause.INVALID_MATCHER),
            id="matcher",
        ),
        pytest.param(
            '{"hooks": "./\\udc80.json"}',
            _unreadable(".claude-plugin/plugin.json", Cause.INVALID_PATH),
            id="reference",
        ),
    ],
)
def test_unpaired_surrogate_is_skipped_and_bake_json_writes(
    tmp_path: Path, manifest: str, expected: UpstreamSurface
) -> None:
    """A lone surrogate escape is a skipped entry, not a bake-stopping crash."""
    vendor_root = _vendor(tmp_path=tmp_path)
    _write(vendor_root / ".claude-plugin" / "plugin.json", manifest)
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to((expected,))
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor_root}
    )
    lock = json.loads(
        (tmp_path / "plugins-baked" / "BAKE.json").read_text(encoding="utf-8")
    )
    assert_that(lock["coverageInputs"]["upstreamSurfaces"]).is_equal_to(
        {"example-vendor": [expected.to_json()]}
    )
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(0)


def test_recorded_surrogate_matcher_fails_check() -> None:
    """--check refuses a recorded matcher that UTF-8 cannot encode."""
    record = {
        "path": "hooks/hooks.json",
        "kind": "hook",
        "name": "Stop",
        "matcher": "\ud800",
        "cause": "",
    }
    with pytest.raises(ValueError, match="invalid path, name, matcher or cause"):
        UpstreamSurface.from_json(record, label="surface")


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        pytest.param(
            {".claude-plugin/plugin.json": "null"},
            _unreadable(".claude-plugin/plugin.json", Cause.NOT_AN_OBJECT),
            id="manifest",
        ),
        pytest.param(
            {"hooks/hooks.json": "null"},
            _unreadable("hooks/hooks.json", Cause.NOT_AN_OBJECT),
            id="default-hooks",
        ),
        pytest.param(
            {".mcp.json": "null"},
            _unreadable(".mcp.json", Cause.NOT_AN_OBJECT),
            id="default-mcp",
        ),
        pytest.param(
            {
                ".claude-plugin/plugin.json": {"hooks": "./named.json"},
                "named.json": "null",
            },
            _unreadable("named.json", Cause.NOT_AN_OBJECT),
            id="named-reference",
        ),
    ],
)
def test_json_null_declaration_is_not_an_object_not_missing(
    tmp_path: Path, files: dict[str, object], expected: UpstreamSurface
) -> None:
    """A present file holding JSON null is malformed, never dropped or missing."""
    vendor_root = _vendor(tmp_path=tmp_path)
    for relative, data in files.items():
        _write(vendor_root / relative, data)
    _registry(repo_root=tmp_path)

    surfaces = _find(repo_root=tmp_path, vendor_root=vendor_root)

    assert_that(surfaces).is_equal_to((expected,))
