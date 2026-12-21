"""Executable skill and agent frontmatter is trust-gated in both planes (#762)."""

import json
from pathlib import Path
from typing import Any

import pytest
from artifact_helpers import bake_fixture, index_at
from assertpy import assert_that

import ai_skills_engine.bake.vendor_plugins as bake_vendor_plugins
from ai_skills_engine import cli
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.payload import _check_frontmatter
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.trust.frontmatter import document_surface

pytest_plugins = ["artifact_helpers", "install_helpers"]
AGENT = "fixture/tools:specialist/reviewer"
SKILL = "fixture/tools:skill/runner"
HEAD = "name: reviewer\ndescription: Reviews code.\n"
HOOKS = (
    "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
    "        - type: command\n          command: ./guard.sh\n"
)
GATED = {
    "hooks": HOOKS,
    "mcpServers": "mcpServers:\n  local:\n    command: npx\n    args: [floating]\n",
    "permissionMode": "permissionMode: bypassPermissions\n",
    "permissionMode-default": "permissionMode: default\n",
    "mcp_servers": "mcp_servers: [github]\n",
    "Hooks": "Hooks: {}\n",
    "tools-bash": "tools: Read, Grep, Bash\n",
    "tools-list": "tools: [Read, Write]\n",
    "tools-wildcard": "tools: '*'\n",
    "tools-task": "tools: Read, Task\n",
    "allowed-tools": "allowed-tools: Bash(git status:*), Read\n",
    "allowedTools-mcp": "allowedTools: [mcp__github__create_issue]\n",
    # Space-separated specs: every one counts, not only the first (#764).
    "spaced": "allowed-tools: Read(./src/**) Bash(git:*)\n",
    "folded": "allowed-tools: >-\n  Read(./src/**)\n  Bash(git:*)\n",
    "spaced-list-item": "tools: [Read, Grep Bash]\n",
    "comma-control": "allowed-tools: Read(./src/**), Bash(git:*)\n",
    # Network tools can carry workspace data out in a URL or query.
    "webfetch": "tools: Read, WebFetch\n",
    "websearch": "allowed-tools: [WebSearch]\n",
    "mcp-sequence": "mcpServers:\n  - existing-server\n  - local: {command: npx}\n",
}
# Tool grant forms checked in every plane.
SPACED = ("spaced", "folded", "comma-control")
CLEAN = {
    "metadata": "model: sonnet\ncolor: blue\nversion: 1.0.0\nlicense: MIT\n",
    "read-only": "tools: Read, Glob, Grep\n",
    "read-only-list": "allowed-tools: [Read, NotebookRead, TodoWrite]\n",
    "scoped-read": "tools: Read(./src/**), LS\n",
    "single-scoped-read": "allowed-tools: Read(./src/**)\n",
    "spaced-read": "allowed-tools: Read(./a b/**) Grep\n",
    "spaced-scope-comma": "tools: Read(./a, b/**), Grep\n",
    "restriction": "disallowedTools: Bash\n",
    "empty": "tools: []\n",
}
MALFORMED = {
    "bom": "\ufeff---\n" + HEAD + "hooks: {}\n---\n",
    "unclosed": "---\n" + HEAD + "hooks: {}\n",
    "indented-fence": " ---\n" + HEAD + "---\n",
    "invalid-yaml": "---\n" + HEAD + "hooks: [\n---\n",
    "list-root": "---\n- hooks\n---\n",
    "scalar-root": "---\nhooks\n---\n",
    "duplicate": "---\n" + HEAD + "tools: Read\ntools: Bash\n---\n",
    "normalized-duplicate": "---\n" + HEAD + "hooks: {}\nHooks: {}\n---\n",
    "alias-duplicate": "---\n"
    + HEAD
    + "allowed-tools: Read\nallowed_tools: Bash\n---\n",
    "non-string-key": "---\n" + HEAD + "on: x\n---\n",
    "tool-mapping": "---\n" + HEAD + "tools: {Bash: true}\n---\n",
    "tool-number": "---\n" + HEAD + "tools: [Read, 1]\n---\n",
    "python-tag": "---\n" + HEAD + "hooks: !!python/name:os.system\n---\n",
    "tool-suffix": "---\n" + HEAD + "allowed-tools: Read(./src/**) ???\n---\n",
    "tool-unclosed": "---\n" + HEAD + "allowed-tools: Read(./src/** Grep\n---\n",
    "tool-glued": "---\n" + HEAD + "allowed-tools: Read(./src/**)Bash\n---\n",
    "tool-empty-entry": "---\n" + HEAD + "tools: Read,, Grep\n---\n",
    "tool-empty": "---\n" + HEAD + "tools: ''\n---\n",
    "mcp-number": "---\n" + HEAD + "mcpServers: [1]\n---\n",
    "mcp-scalar-server": "---\n" + HEAD + "mcpServers: {local: npx}\n---\n",
    "mcp-named-scalar": "---\n" + HEAD + "mcpServers: [{local: npx}]\n---\n",
    # A repeated name cannot overwrite an earlier server in either order (#764).
    "mcp-duplicate-named": "---\n"
    + HEAD
    + "mcpServers:\n  - local: {command: npx, args: [floating]}\n"
    + "  - local: {command: node, args: [server.js]}\n---\n",
    # A scalar server field beside a nested server config is ambiguous.
    "mcp-mixed-shape": "---\n"
    + HEAD
    + "mcpServers: [{type: stdio, local: {command: npx}}]\n---\n",
    "mcp-mixed-fields": "---\n"
    + HEAD
    + "mcpServers: [{type: {command: npx}, command: node}]\n---\n",
    "dots-fence": "---\n" + HEAD + "hooks: {}\n...\n",
    "merge-key": "---\n" + HEAD + "x: &b {tools: Bash}\n<<: *b\n---\n",
}
MIXED = (
    "mcpServers:\n  - existing-server\n" "  - local: {command: npx, args: [floating]}\n"
)
# A server named like a list position next to a direct definition (#764).
FLOATING = "  - {'#1': {command: npx, args: [floating]}}\n"
DIRECT = "  - {command: node, args: [server.js]}\n"
COLLIDING = {
    "named-first": "mcpServers:\n" + FLOATING + DIRECT,
    "direct-first": "mcpServers:\n" + DIRECT + FLOATING,
    "direct-at-name": "mcpServers:\n  - existing-server\n" + DIRECT + FLOATING,
}
# A server named like a definition field stays a named server (#764).
TYPE_NAMED = "mcpServers: [{type: {command: npx, args: [floating]}}]\n"
# Command hooks beside prompt, agent and http hooks keep their argv (#764).
FLOATING_HOOK = "        - {type: command, command: npx floating}\n"
MIXED_HOOKS = (
    "hooks:\n  PreToolUse:\n    - matcher: Bash\n      hooks:\n"
    "        - {type: prompt, prompt: Check the call.}\n"
    + FLOATING_HOOK
    + "  Stop:\n    - hooks:\n        - {type: agent, prompt: Verify.}\n"
    "        - {type: http, url: 'https://hooks.example/stop'}\n"
)
# A decoy entry next to a floating launcher must never drop the launcher.
DECOY_HOOKS = {
    "hooks-list": "hooks:\n  - {type: command, command: npx floating}\n",
    "hooks-scalar": "hooks: npx floating\n",
    "event-mapping": "hooks:\n  PreToolUse: {hooks: [{type: command, command: npx}]}\n",
    "registration-scalar": "hooks:\n  PreToolUse:\n    - npx floating\n",
    "registration-no-hooks": "hooks:\n  PreToolUse:\n    - {matcher: Bash}\n",
    "matcher-mapping": "hooks:\n  PreToolUse:\n    - matcher: {}\n      hooks:\n"
    + FLOATING_HOOK,
    "hook-scalar": "hooks:\n  PreToolUse:\n    - hooks:\n        - decoy\n"
    + FLOATING_HOOK,
    "hook-no-type": "hooks:\n  PreToolUse:\n    - hooks:\n        - {prompt: x}\n"
    + FLOATING_HOOK,
    "hook-unknown-type": "hooks:\n  PreToolUse:\n    - hooks:\n"
    "        - {type: decoy}\n" + FLOATING_HOOK,
    "command-missing": "hooks:\n  PreToolUse:\n    - hooks:\n"
    "        - {type: command}\n" + FLOATING_HOOK,
    "command-list": "hooks:\n  PreToolUse:\n    - hooks:\n"
    "        - {type: command, command: [npx, floating]}\n",
    "prompt-with-command": "hooks:\n  PreToolUse:\n    - hooks:\n"
    "        - {type: prompt, prompt: x, command: npx floating}\n",
    "http-no-url": "hooks:\n  PreToolUse:\n    - hooks:\n"
    "        - {type: http}\n" + FLOATING_HOOK,
    "http-literal-header": "hooks:\n  PreToolUse:\n    - hooks:\n"
    "        - {type: http, url: 'https://x', headers: {A: secret}}\n" + FLOATING_HOOK,
}


def _surface(text: str) -> dict[str, Any]:
    """Return a surface that must exist."""
    surface = document_surface(text=text)
    if surface is None:
        pytest.fail("expected an execution surface")
    return surface


def _document(extra: str) -> str:
    """Return an agent document with ``extra`` frontmatter lines."""
    return f"---\n{HEAD}{extra}---\nReview the diff.\n"


@pytest.mark.parametrize("extra", GATED.values(), ids=GATED.keys())
def test_executable_keys_are_gated(extra: str) -> None:
    """Execution, server, permission and privileged tool keys yield a surface."""
    surface = _surface(_document(extra))
    assert_that(surface["frontmatter"]).is_length(1)


@pytest.mark.parametrize("extra", CLEAN.values(), ids=CLEAN.keys())
def test_instruction_only_frontmatter_is_not_gated(extra: str) -> None:
    """Metadata and read-only tool lists stay installable by default."""
    assert_that(document_surface(text=_document(extra))).is_none()


@pytest.mark.parametrize("text", MALFORMED.values(), ids=MALFORMED.keys())
def test_malformed_frontmatter_fails_closed(text: str) -> None:
    """Parser quirks cannot hide an executable key."""
    with pytest.raises(ValueError):
        document_surface(text=text)


def test_hook_and_server_commands_are_extracted() -> None:
    """Standard shapes contribute argv, events and launcher pins to the grant."""
    surface = _surface(_document(HOOKS + GATED["mcpServers"]))
    assert_that(surface["events"]).is_equal_to(["PreToolUse"])
    assert_that(surface["commands"]).is_equal_to(
        [["npx", "floating"], ["sh", "-c", "./guard.sh"]]
    )
    assert_that(surface["launchers"]).is_equal_to(
        [{"tool": "npx", "pinned": False}, {"tool": "sh", "pinned": False}]
    )


def test_inline_server_sequences_are_extracted() -> None:
    """Named and direct inline servers in a list contribute their launchers."""
    # The TypeScript evaluator test reads the same surface.
    shared = Path(__file__).parent / "fixtures/trust/frontmatter-mcp-sequence.json"
    assert_that(_surface(_document(MIXED))).is_equal_to(json.loads(shared.read_text()))
    direct = "mcpServers:\n  - {command: uvx, args: [tool]}\n"
    assert_that(_surface(_document(MIXED))["launchers"]).is_equal_to(
        [{"tool": "npx", "pinned": False}]
    )
    assert_that(_surface(_document(direct))["commands"]).is_equal_to([["uvx", "tool"]])
    assert_that(_surface(_document("mcpServers: [github]\n"))["commands"]).is_empty()


@pytest.mark.parametrize("extra", COLLIDING.values(), ids=COLLIDING.keys())
def test_direct_servers_never_overwrite_named_ones(extra: str) -> None:
    """A direct definition keeps every named server's launcher in the surface."""
    # The TypeScript evaluator test reads the same surface.
    shared = Path(__file__).parent / "fixtures/trust/frontmatter-mcp-collision.json"
    expected = json.loads(shared.read_text())
    surface = _surface(_document(extra))
    assert_that(surface["commands"]).is_equal_to(expected["commands"])
    assert_that(surface["launchers"]).is_equal_to(expected["launchers"])
    if extra == COLLIDING["named-first"]:
        assert_that(surface).is_equal_to(expected)


def test_field_named_servers_are_extracted() -> None:
    """A server named ``type`` is a named server, not a direct definition."""
    surface = _surface(_document(TYPE_NAMED))
    assert_that(surface["commands"]).is_equal_to([["npx", "floating"]])
    assert_that(surface["launchers"]).is_equal_to([{"tool": "npx", "pinned": False}])


def test_direct_servers_keep_mapping_fields() -> None:
    """Environment and header mappings do not make a definition a named server."""
    extra = (
        "mcpServers:\n  - {command: uvx, args: [tool], env: {TOKEN: '${env:TOKEN}'}}\n"
    )
    assert_that(_surface(_document(extra))["commands"]).is_equal_to([["uvx", "tool"]])


def test_mixed_hook_types_keep_command_launchers() -> None:
    """Prompt, agent and http hooks never suppress a sibling command hook."""
    # The TypeScript evaluator test reads the same surface.
    shared = Path(__file__).parent / "fixtures/trust/frontmatter-mixed-hooks.json"
    assert_that(_surface(_document(MIXED_HOOKS))).is_equal_to(
        json.loads(shared.read_text())
    )


@pytest.mark.parametrize("extra", DECOY_HOOKS.values(), ids=DECOY_HOOKS.keys())
def test_malformed_hooks_fail_closed(extra: str) -> None:
    """A decoy or nonstandard hook entry refuses the document outright."""
    with pytest.raises(ValueError):
        document_surface(text=_document(extra))


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_line_endings_cannot_hide_keys(newline: str) -> None:
    """CRLF and CR documents classify like LF ones."""
    text = _document(GATED["permissionMode"]).replace("\n", newline)
    assert_that(_surface(text)["frontmatter"]).is_length(1)


def test_yaml_aliases_resolve_before_classification() -> None:
    """An alias cannot hide a server command or a privileged tool."""
    text = _document(
        "x: &s {command: npx, args: [floating]}\nmcpServers: {local: *s}\n"
    )
    assert_that(_surface(text)["commands"]).is_equal_to([["npx", "floating"]])
    assert_that(_surface(_document("x: &t Bash\ntools: *t\n"))).is_not_none()


def _add(root: Path, *, role: str, name: str, path: str, text: str) -> None:
    """Declare one included capability in the artifact fixture.

    Args:
        root: Artifact fixture repository.
        role: Capability role.
        name: Capability ID.
        path: Source path.
        text: Markdown entrypoint content.
    """
    target = root / path / "SKILL.md" if role == "skill" else root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    manifest = root / "ai-skills.yaml"
    document = read_document(manifest)
    package = document["packages"][0]
    package["capabilities"].append({"id": name, "role": role, "path": path})
    package["include"].append(f"fixture/tools:{role}/{name}")
    manifest.write_text(dump_document(document))


def _removed(
    directory: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> dict[str, str]:
    """Return install-plane filter removals for the built catalog."""
    args = ["--artifacts", str(directory), "--repo-root", str(consumer)]
    assert_that(cli.main(["install", "--dry-run", "--json", *args])).is_zero()
    removed: dict[str, str] = json.loads(capsys.readouterr().out)["removed"]
    return removed


def _grant(
    consumer: Path, directory: Path, key: str, *, forbid_unpinned: bool = False
) -> None:
    """Write the exact digest-bound grant the index proposes for ``key``."""
    item = next(
        record
        for record in index_at(directory)["packages"][0]["capabilities"]
        if record["id"] == key
    )
    surface = {k: v for k, v in item["execSurface"].items() if k != "launchers"}
    grant = {"capability": key, "origin": item["origin"], "digest": item["treeDigest"]}
    trust: dict[str, Any] = {"grants": [{**grant, **surface}]}
    if forbid_unpinned:
        trust["forbidUnpinnedLaunchers"] = True
    (consumer / "ai-skills.yaml").write_text(
        dump_document({"policy": {"trust": trust}})
    )


@pytest.mark.parametrize(
    "extra",
    [MIXED, TYPE_NAMED, *COLLIDING.values(), MIXED_HOOKS],
    ids=["mixed", "type-named", *COLLIDING.keys(), "mixed-hooks"],
)
def test_inline_server_sequence_obeys_launcher_pins(
    artifact_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    extra: str,
) -> None:
    """An exact grant cannot admit a floating launcher from a server list."""
    _add(
        artifact_repo,
        role="specialist",
        name="reviewer",
        path="agents/reviewer.md",
        text=_document(extra),
    )
    directory = tmp_path / "artifacts"
    bake_fixture(root=artifact_repo, destination=directory)
    _grant(consumer, directory, AGENT)
    assert_that(_removed(directory, consumer, capsys)).does_not_contain_key(AGENT)
    _grant(consumer, directory, AGENT, forbid_unpinned=True)
    assert_that(_removed(directory, consumer, capsys)[AGENT]).is_equal_to(
        "policy-blocked: unpinned-launcher"
    )


@pytest.mark.parametrize(
    "name", ["hooks", "mcpServers", "permissionMode", "tools-bash", *SPACED]
)
def test_artifact_agent_requires_grant(
    artifact_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    """A gated agent is refused without a matching grant and kept with one."""
    _add(
        artifact_repo,
        role="specialist",
        name="reviewer",
        path="agents/reviewer.md",
        text=_document(GATED[name]),
    )
    directory = tmp_path / "artifacts"
    bake_fixture(root=artifact_repo, destination=directory)
    record = next(
        item
        for item in index_at(directory)["packages"][0]["capabilities"]
        if item["id"] == AGENT
    )
    assert_that(record).contains_key("origin", "execSurface")
    assert_that(_removed(directory, consumer, capsys)[AGENT]).is_equal_to(
        "policy-blocked: trust-missing"
    )
    _grant(consumer, directory, AGENT)
    assert_that(_removed(directory, consumer, capsys)).does_not_contain_key(AGENT)
    # The grant is bound to the delivered bytes.
    agent = artifact_repo / "agents/reviewer.md"
    agent.write_text(agent.read_text() + "More.\n")
    rebuilt = tmp_path / "rebuilt"
    bake_fixture(root=artifact_repo, destination=rebuilt)
    assert_that(_removed(rebuilt, consumer, capsys)[AGENT]).is_equal_to(
        "policy-blocked: trust-digest-changed"
    )


def test_clean_agent_installs_by_default(
    artifact_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An instruction-only specialist has no surface and needs no grant."""
    _add(
        artifact_repo,
        role="specialist",
        name="reviewer",
        path="agents/reviewer.md",
        text=_document(CLEAN["metadata"] + CLEAN["read-only"]),
    )
    directory = tmp_path / "artifacts"
    bake_fixture(root=artifact_repo, destination=directory)
    record = next(
        item
        for item in index_at(directory)["packages"][0]["capabilities"]
        if item["id"] == AGENT
    )
    assert_that(record).does_not_contain_key("origin", "execSurface")
    assert_that(_removed(directory, consumer, capsys)).is_empty()


def _skill(extra: str) -> str:
    """Return a ``runner`` skill document with ``extra`` frontmatter lines."""
    return f"---\nname: runner\ndescription: Runs.\n{extra}---\nRun.\n"


@pytest.mark.parametrize(
    "tools",
    ["allowed-tools: Bash\n", *(GATED[k] for k in SPACED)],
    ids=["bash", *SPACED],
)
def test_artifact_skill_requires_grant_before_delivery(
    artifact_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    tools: str,
) -> None:
    """A skill pre-approving shell tools reaches the host only after a grant."""
    text = _skill(tools)
    _add(artifact_repo, role="skill", name="runner", path="skills/runner", text=text)
    directory = tmp_path / "artifacts"
    bake_fixture(root=artifact_repo, destination=directory)
    args = ["install", "--global", "--artifacts", str(directory), "-a", "cursor"]
    assert_that(cli.main([*args, "-y", "--json"])).is_zero()
    removed = json.loads(capsys.readouterr().out)["removed"]
    assert_that(removed[SKILL]).is_equal_to("policy-blocked: trust-missing")
    assert_that((consumer / ".cursor/skills/runner").exists()).is_false()
    assert_that((consumer / ".cursor/skills/start/SKILL.md").is_file()).is_true()
    _grant(Path.cwd(), directory, SKILL)
    assert_that(cli.main([*args, "-y", "--json"])).is_zero()
    assert_that(json.loads(capsys.readouterr().out)["removed"]).is_empty()
    assert_that((consumer / ".cursor/skills/runner/SKILL.md").is_file()).is_true()


@pytest.mark.parametrize("name", ["hooks", *SPACED])
def test_install_rechecks_delivered_frontmatter(name: str) -> None:
    """An index that omits a surface cannot smuggle a gated skill."""
    data = _skill(GATED[name]).encode()
    with pytest.raises(InstallError, match="surface mismatch"):
        _check_frontmatter(key=SKILL, data=data, record={})


@pytest.mark.parametrize("name", ["bom", "tool-suffix", "tool-unclosed"])
def test_install_recheck_refuses_malformed_frontmatter(name: str) -> None:
    """Delivered frontmatter the classifier cannot read is refused."""
    with pytest.raises(InstallError, match="policy-blocked"):
        _check_frontmatter(key=SKILL, data=MALFORMED[name].encode(), record={})


def test_install_recheck_accepts_scoped_read() -> None:
    """A single scoped read tool matches an index record without a surface."""
    data = _skill(CLEAN["single-scoped-read"]).encode()
    _check_frontmatter(key=SKILL, data=data, record={})


@pytest.mark.parametrize("text", MALFORMED.values(), ids=MALFORMED.keys())
def test_artifact_build_fails_on_malformed_agent(
    artifact_repo: Path, tmp_path: Path, text: str
) -> None:
    """Malformed agent frontmatter stops the build instead of shipping."""
    _add(
        artifact_repo,
        role="specialist",
        name="reviewer",
        path="agents/reviewer.md",
        text=text,
    )
    with pytest.raises((TypeError, ValueError)):
        bake_fixture(root=artifact_repo, destination=tmp_path / "artifacts")


def _legacy(tmp_path: Path, *, agent: str, skill: str, wildcard: bool) -> None:
    """Bake one vendor plugin with one agent and one skill.

    Args:
        tmp_path: Isolated repository root.
        agent: Agent document.
        skill: ``SKILL.md`` document for skill ``alpha``.
        wildcard: Whether skills are discovered by ``*``.
    """
    tmp_path.mkdir(exist_ok=True)
    vendor = tmp_path / "vendor-src"
    (vendor / "skills/alpha").mkdir(parents=True)
    (vendor / "skills/alpha/SKILL.md").write_text(skill, encoding="utf-8")
    (vendor / "agents").mkdir()
    (vendor / "agents/reviewer.md").write_text(agent, encoding="utf-8")
    skills = '"*"' if wildcard else "\n          - alpha"
    (tmp_path / "vendors.yaml").write_text(
        "---\nvendors:\n  - id: example-vendor\n    repo: owner/example\n"
        f'    sha: "{"a" * 40}"\n    displayRef: latest\n    skillRoots: [skills]\n'
        "    plugins:\n      - id: example-plugin\n        description: Example.\n"
        f"        skillsRoot: skills\n        skills: {skills}\n"
        "        agents: [reviewer]\n    license: MIT\n"
        "    homepage: https://github.com/owner/example\n",
        encoding="utf-8",
    )
    (tmp_path / "bundles.yaml").write_text("---\ngroups: {}\n", encoding="utf-8")
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor}
    )


ALPHA = "---\nname: alpha\ndescription: Alpha.\n---\n"


@pytest.mark.parametrize(
    "extra",
    [GATED[key] for key in ("hooks", "mcpServers", "permissionMode", *SPACED)],
    ids=["hooks", "mcpServers", "permissionMode", *SPACED],
)
def test_legacy_bake_refuses_executable_agent(tmp_path: Path, extra: str) -> None:
    """The legacy plane has no grant step, so a gated agent stops the bake."""
    with pytest.raises(ValueError, match="agent reviewer: executable frontmatter"):
        _legacy(tmp_path, agent=_document(extra), skill=ALPHA, wildcard=True)
    assert_that((tmp_path / "plugins-baked/example-plugin").exists()).is_false()


@pytest.mark.parametrize("text", MALFORMED.values(), ids=MALFORMED.keys())
def test_legacy_bake_refuses_malformed_agent(tmp_path: Path, text: str) -> None:
    """Malformed agent frontmatter fails closed in the legacy plane too."""
    with pytest.raises(ValueError, match="invalid frontmatter"):
        _legacy(tmp_path, agent=text, skill=ALPHA, wildcard=True)


def test_legacy_bake_delivers_clean_agent(tmp_path: Path) -> None:
    """Instruction-only agents and scoped read skills still bake."""
    _legacy(
        tmp_path,
        agent=_document(CLEAN["metadata"] + CLEAN["read-only"]),
        skill=ALPHA.removesuffix("---\n") + CLEAN["single-scoped-read"] + "---\n",
        wildcard=True,
    )
    plugin = tmp_path / "plugins-baked/example-plugin"
    assert_that((plugin / "agents/reviewer.md").is_file()).is_true()
    assert_that((plugin / "skills/alpha/SKILL.md").is_file()).is_true()


@pytest.mark.parametrize(
    "tools",
    ["allowed-tools: Bash(rm:*)\n", *(GATED[k] for k in SPACED)],
    ids=["bash", *SPACED],
)
def test_legacy_bake_skips_or_refuses_privileged_skill(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], tools: str
) -> None:
    """Wildcard discovery skips a gated skill; an explicit one stops the bake."""
    skill = f"---\nname: alpha\ndescription: Alpha.\n{tools}---\n"
    clean = _document("")
    _legacy(tmp_path / "wild", agent=clean, skill=skill, wildcard=True)
    assert_that(capsys.readouterr().out).contains(
        "bake: skipped skills/alpha: executable frontmatter (allowed-tools)"
    )
    plugin = tmp_path / "wild/plugins-baked/example-plugin"
    assert_that((plugin / "skills/alpha").exists()).is_false()
    with pytest.raises(ValueError, match="executable frontmatter"):
        _legacy(tmp_path / "explicit", agent=clean, skill=skill, wildcard=False)
