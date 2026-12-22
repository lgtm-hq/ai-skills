"""Install real artifact payloads into isolated host files without starting hosts."""

import json
from pathlib import Path
from typing import Any

import pytest
from artifact_helpers import bake_fixture, index_at
from assertpy import assert_that
from install_helpers import profile_path, run

from ai_skills_engine import cli
from ai_skills_engine.install.config_keys import Config
from ai_skills_engine.install.config_text import edit_table, table
from ai_skills_engine.install.delivery import rollback
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.executable import TARGETS
from ai_skills_engine.install.profile import Profile, dump_profile, load_profile
from ai_skills_engine.inventory.roles import inspect_role
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.identity import Role
from ai_skills_engine.trust.evaluate import proposal

pytest_plugins = ["install_helpers"]

HOOK = {
    "command": ["bash", "${CAPABILITY_ROOT}/start.sh"],
    "event": "session-start",
    "blocking": False,
    "timeoutSeconds": 10,
}
SERVER = {
    "server": "example",
    "transport": "stdio",
    "command": ["example-cli", "run"],
    "env": {"EXAMPLE": "${env:EXAMPLE}"},
}


@pytest.fixture
def catalog(tmp_path: Path) -> Path:
    """Bake a real two-role package with a sentinel script."""
    root = tmp_path / "source"
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "hooks.json").write_text(json.dumps(HOOK))
    (hooks / "start.sh").write_text("exit 99\n")
    (root / ".mcp.json").write_text(json.dumps(SERVER))
    (root / "LICENSE").write_text("MIT License\n")
    doc = {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": {"id": "fixture", "repo": "fixture/pub"},
        "packages": [
            {
                "id": "tools",
                "capabilities": [
                    {"id": "start", "role": "lifecycle", "path": "hooks"},
                    {"id": "server", "role": "integration", "path": ".mcp.json"},
                ],
            }
        ],
        "exports": ["tools"],
    }
    (root / "ai-skills.yaml").write_text(dump_document(doc))
    output = tmp_path / "catalog"
    bake_fixture(root=root, destination=output)
    return output


def _grant(
    consumer: Path, catalog: Path, config: tuple[dict[str, Any], ...] = ()
) -> Path:
    """Approve only the exact published digest and declared commands."""
    grants = [
        proposal(record=item)
        for item in index_at(catalog)["packages"][0]["capabilities"]
    ]
    profile: Path = profile_path(consumer)
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile.write_bytes(
        dump_profile(
            Profile(
                policy={
                    "apiVersion": "ai-skills.dev/policy/v1",
                    "trust": {"grants": grants},
                },
                config=config,
            )
        )
    )
    return profile


@pytest.mark.parametrize(
    ("host", "server", "hook"),
    [
        ("cursor", ".cursor/mcp.json", ".cursor/hooks.json"),
        ("claude-code", ".claude.json", ".claude/settings.json"),
        ("codex", ".codex/config.toml", None),
    ],
)
def test_host_round_trip(
    consumer: Path,
    catalog: Path,
    capsys: pytest.CaptureFixture[str],
    host: str,
    server: str,
    hook: str | None,
) -> None:
    """Trust gates delivery and removal preserves every unrelated byte."""
    target = consumer / server
    target.parent.mkdir(exist_ok=True)
    foreign = (
        b'# prefs\r\nmodel = "x"  # inline\r\n[mcp_servers.other]\r\ncommand = "a"'
        if host == "codex"
        else b'{ "unicode" : "\\u0061", "mcpServers": { "other" : {"command":"a"} } }\n'
    )
    target.write_bytes(foreign)
    original = (
        b'{ "hooks" : { "SessionStart":[{"other": true}],'
        b' "sessionStart": [ {"foreign":1} ] } }\n'
    )
    if hook:
        (consumer / hook).parent.mkdir(exist_ok=True)
        (consumer / hook).write_bytes(original)
    args = [
        "--global",
        "--artifacts",
        str(catalog),
        "--bundle",
        "tools",
        "-a",
        host,
        "--mode",
        "user-explode",
        "-y",
    ]
    status, report, error = run(capsys, "install", *args, "--dry-run")
    assert_that(status).described_as(error).is_zero()
    assert_that(str(report)).contains("policy-blocked")
    assert_that(target.read_bytes()).is_equal_to(foreign)
    profile = _grant(consumer, catalog)
    for command in ["install", "update"]:
        status, report, error = run(capsys, command, *args)
        assert_that(status).described_as(error).is_zero()
        claims = load_profile(profile).receipts["fixture/tools"]["configKeys"]
        assert_that(claims).is_length(2 if hook else 1)
        assert_that(target.read_text()).contains("example-cli")
        if hook:
            assert_that((consumer / hook).read_text().count("start.sh")).is_equal_to(1)
        else:
            assert_that(str(report)).contains("platform-unavailable")
    assert_that(cli.main(["remove", "--global", "-a", host])).is_zero()
    assert_that(target.read_bytes()).is_equal_to(foreign)
    if hook:
        assert_that((consumer / hook).read_bytes()).is_equal_to(original)
    rollback(profile)
    assert_that(target.read_text()).contains("example-cli")


@pytest.mark.parametrize(
    "word",
    [
        "/outside/test",
        "../escape",
        "./local",
        "C:\\test",
        "${CAPABILITY_ROOT}/../escape",
        "${CAPABILITY_ROOT}//tmp",
        "--file=/tmp/a",
        "$(pwd)",
    ],
)
def test_unsafe_hook(tmp_path: Path, word: str) -> None:
    """Reject absolute, traversal and indirectly supplied foreign paths."""
    path = tmp_path / "hook.json"
    path.write_text(json.dumps({**HOOK, "command": ["bash", word]}))
    with pytest.raises(ValueError, match="CAPABILITY_ROOT"):
        inspect_role(source=path, role=Role.LIFECYCLE)


@pytest.mark.parametrize("action", ["rename", "keep-existing", "replace-owned"])
def test_conflict(action: str) -> None:
    """A replace decision never grants authority over an unowned key."""
    edit = Config(".claude.json", b'{"mcpServers":{"x":{"command":"foreign"}}}', [])
    target = {"kind": "mcp-server", "host": "claude-code", "key": "x"}
    args: dict[str, Any] = {
        "key": "x",
        "host": "claude-code",
        "package": "pub/pkg",
        "owner": "pub/pkg:integration/x",
        "hook": False,
        "value": {"command": "incoming"},
    }
    with pytest.raises(InstallError, match="overrides"):
        edit.put(**args, rules=[])
    rules = [
        {
            "capability": args["owner"],
            "target": target,
            "resolution": action,
            "alias": "other",
        }
    ]
    if action == "replace-owned":
        with pytest.raises(InstallError, match="conflict"):
            edit.put(**args, rules=rules)
    else:
        edit.put(**args, rules=rules)
        assert_that("other" in edit.data["mcpServers"]).is_equal_to(action == "rename")
    assert_that(edit.data["mcpServers"]["x"]["command"]).is_equal_to("foreign")


@pytest.mark.parametrize("resolution", ["rename", "keep-existing", "replace-owned"])
def test_update_replays_decision(
    consumer: Path, catalog: Path, capsys: pytest.CaptureFixture[str], resolution: str
) -> None:
    """Persist answers independently of receipts, including explicit takeovers."""
    target = consumer / ".cursor/mcp.json"
    target.parent.mkdir()
    target.write_text('{"mcpServers":{"example":{"command":"other"}}}')
    rule = {
        "capability": "fixture/tools:integration/server",
        "target": {"host": "cursor", "kind": "mcp-server", "key": "example"},
        "resolution": resolution,
    }
    if resolution == "rename":
        rule["alias"] = "second"
    profile = _grant(consumer, catalog, (rule,))
    args = [
        "--global",
        "--artifacts",
        str(catalog),
        "--bundle",
        "tools",
        "-a",
        "cursor",
        "-y",
    ]
    if resolution == "replace-owned":
        status, _, error = run(capsys, "install", *args)
        assert_that(status).is_equal_to(1)
        assert_that(error).contains("overrides", "keep-existing")
        target.unlink()
    for command in ["install", "update"]:
        status, _, error = run(capsys, command, *args)
        assert_that(status).described_as(error).is_zero()
        servers = json.loads(target.read_bytes())["mcpServers"]
        expected = "example-cli" if resolution == "replace-owned" else "other"
        assert_that(servers["example"]["command"]).is_equal_to(expected)
        assert_that("second" in servers).is_equal_to(resolution == "rename")
        assert_that(load_profile(profile).config).is_equal_to((rule,))


def test_replace_owned_and_drift() -> None:
    """Replacement records the previous hash and a later manual edit survives."""
    config = Config(".claude.json", None, [])
    first = "fixture/pkg:integration/first"
    second = "fixture/pkg:integration/second"
    args: dict[str, Any] = {
        "key": "x",
        "host": "claude-code",
        "package": "fixture/pkg",
        "hook": False,
    }
    config.put(**args, owner=first, value={"command": "first"}, rules=[])
    config.retire(set())
    previous = config.claims[0]["hash"]
    config = Config(config.name, config.render(), config.claims)
    target = {"kind": "mcp-server", "key": "x", "host": "claude-code"}
    with pytest.raises(InstallError, match="conflict"):
        config.put(**args, owner=second, value={"command": "second"}, rules=[])
    config.put(
        **args,
        owner=second,
        value={"command": "second"},
        rules=[{"target": target, "capability": second, "resolution": "replace-owned"}],
    )
    assert_that(config.claims[0]["previousHash"]).is_equal_to(previous)
    config.retire(set())
    edited = config.text.replace("second", "manual").encode()
    config = Config(config.name, edited, config.claims)
    config.retire({("fixture/pkg", "claude-code")})
    assert_that(config.render()).is_equal_to(edited)
    assert_that(config.drift).is_not_empty()


def test_crash_recovery(
    consumer: Path,
    catalog: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Leave a pending journal after the first config edit, then recover offline."""
    from ai_skills_engine.install import delivery

    path = _grant(consumer, catalog)
    before = path.read_bytes()
    target = consumer / ".claude.json"
    original = b'{ "foreign": true }\n'
    target.write_bytes(original)
    write = delivery._write

    def interrupt(file: Path, data: Any) -> None:
        """Simulate a crash after the config rename."""
        write(file, data)
        if file == target:
            raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_write", interrupt)
        patch.setattr(delivery, "_restore", lambda *_args, **_kwargs: None)
        status, _, error = run(
            capsys,
            "install",
            "--global",
            "--artifacts",
            str(catalog),
            "--bundle",
            "tools",
            "-a",
            "claude-code",
            "-y",
        )
        assert_that(status).described_as(error).is_equal_to(1)
        assert_that(target.read_text()).contains("example-cli")
    rollback(path)
    assert_that(target.read_bytes()).is_equal_to(original)
    assert_that(path.read_bytes()).is_equal_to(before)


def test_claude_payloads_and_semantic_loss() -> None:
    """Map commands and event names exactly, omitting unrepresentable vetoes."""
    from ai_skills_engine.executables import entries
    from ai_skills_engine.install.executable import loss

    command = {
        "type": "command",
        "command": 'bash "${CLAUDE_PLUGIN_ROOT}/hooks/start.sh"',
        "timeout": 10,
    }
    hooks = {"hooks": {"SessionStart": [{"hooks": [command]}]}}
    assert_that(entries("lifecycle", hooks)).is_equal_to([HOOK])
    servers = {
        "mcpServers": {
            "example": {
                "command": "example-cli",
                "args": ["run"],
                "env": SERVER["env"],
            }
        }
    }
    assert_that(entries("integration", servers)).is_equal_to([SERVER])
    changed = [{**HOOK, "blocking": True}]
    assert_that(loss("cursor", "lifecycle", changed) or "").starts_with("partial")
    other = {"hooks": {"Notification": [{"hooks": [command]}]}}
    unknown = entries("lifecycle", other)
    assert_that(loss("claude-code", "lifecycle", unknown) or "").starts_with(
        "platform-unavailable"
    )


@pytest.mark.parametrize(
    ("role", "data"),
    [
        ("lifecycle", {**HOOK, "event": "unrecognized"}),
        ("lifecycle", {**HOOK, "blocking": 1}),
        ("lifecycle", {**HOOK, "timeoutSeconds": 0}),
        ("integration", {**SERVER, "url": "https://example.org"}),
        ("integration", {**SERVER, "transport": "http"}),
        ("integration", {**SERVER, "env": {"EXAMPLE": "literal"}}),
    ],
)
def test_invalid_declaration(role: str, data: dict[str, Any]) -> None:
    """Fail closed on ambiguous transport, secret and lifecycle inputs."""
    from ai_skills_engine.executables import entries

    with pytest.raises(ValueError):
        entries(role, data)


def test_native_codex_server(
    catalog: Path,
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise MCP-only native delivery with the offline Codex CLI fixture."""
    import shutil
    import subprocess  # nosec B404 - replace the host CLI with the fixture

    from test_codex_plugin import Codex

    binary = Codex(consumer)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(consumer))
    monkeypatch.setattr(shutil, "which", lambda name: "/fixture/codex")
    monkeypatch.setattr(subprocess, "run", binary.invoke)
    _grant(consumer, catalog)
    args = [
        "--global",
        "--artifacts",
        str(catalog),
        "--bundle",
        "tools",
        "-a",
        "codex",
        "--mode",
        "native-plugin",
        "-y",
    ]
    exclude = ["--exclude", "capability:fixture/tools:lifecycle/start"]
    for action in ["install", "update"]:
        extra = exclude if action == "install" else []
        status, _, error = run(capsys, action, *args, *extra)
        assert_that(status).described_as(error).is_zero()
        assert_that((binary.source / ".mcp.json").read_text()).contains("example-cli")
        assert_that(binary.config.read_text()).does_not_contain("example-cli")
    assert_that(cli.main(["remove", "--global", "-a", "codex"])).is_zero()
    assert_that((binary.source / ".mcp.json").exists()).is_false()


def test_shared_executable_is_removed_only_after_last_package() -> None:
    """Two root packages may carry one identical executable dependency."""
    config = Config(".claude.json", None, [])
    packages = ("example/one", "example/two")
    for package in packages:
        config.put(
            host="claude-code",
            owner="example/shared:integration/service",
            package=package,
            key="service",
            value={"command": "server"},
            hook=False,
            rules=[],
        )
    config.retire(set())
    assert_that(config.claims).is_length(2)
    assert_that(config.text.count("server")).is_equal_to(1)
    original = config.render()
    config = Config(config.name, original, config.claims)
    config.retire({(packages[0], "claude-code")})
    assert_that(config.render()).is_equal_to(original)
    assert_that(config.claims).is_length(1)
    config.retire({(packages[1], "claude-code")})
    assert_that(config.render()).is_none()


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "npx"},
        {"command": [["uvx"]]},
        {"command": []},
        {"url": []},
        {"url": {}},
    ],
)
def test_invalid_single_entry_surface(entry: dict[str, Any]) -> None:
    """Reject malformed normalized entries even without prior schema checks."""
    from ai_skills_engine.trust.surface import extract_surface

    with pytest.raises(ValueError, match="command|endpoint"):
        extract_surface(role="integration", data={"server": "example", **entry})


@pytest.mark.parametrize(
    ("host", "name", "marker"),
    [
        ("claude-code", ".claude.json", "example-cli"),
        ("claude-code", ".claude/settings.json", "start.sh"),
        ("cursor", ".cursor/mcp.json", "example-cli"),
        ("cursor", ".cursor/hooks.json", "start.sh"),
        ("codex", ".codex/config.toml", "example-cli"),
    ],
)
@pytest.mark.parametrize("scenario", ["rollback", "drift", "crash", "remove"])
def test_shared_config_recovery(
    consumer: Path,
    catalog: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    host: str,
    name: str,
    marker: str,
    scenario: str,
) -> None:
    """A host rewrite must neither block recovery nor leak into durable state."""
    import base64

    from ai_skills_engine.install import delivery

    profile = _grant(consumer, catalog)
    target = consumer / name
    target.parent.mkdir(exist_ok=True)
    sentinel = "token-private-123456789"
    foreign = (
        f'account = "{sentinel}"\nnumStartups = 42\n'
        if host == "codex"
        else f'{{ "account": "{sentinel}", "numStartups": 42 }}\n'
    )
    target.write_text(foreign)
    args = [
        "--global",
        "--artifacts",
        str(catalog),
        "--bundle",
        "tools",
        "-a",
        host,
        "--mode",
        "user-explode",
        "-y",
    ]
    write = delivery._write

    def interrupt(file: Path, data: Any) -> None:
        """Leave the transaction pending immediately after publishing this file."""
        write(file, data)
        if file == target:
            raise OSError("interrupted")

    with monkeypatch.context() as patch:
        if scenario == "crash":
            patch.setattr(delivery, "_write", interrupt)
            patch.setattr(delivery, "_restore", lambda *_args, **_kwargs: None)
        status, _, error = run(capsys, "install", *args)
        assert_that(status).described_as(error).is_equal_to(int(scenario == "crash"))
    assert_that(target.read_text()).contains(marker)
    if scenario == "remove":
        assert_that(cli.main(["remove", "--global", "-a", host])).is_zero()
    for file in profile.parent.rglob("*"):
        if file.is_file():
            assert_that(file.read_bytes()).does_not_contain(sentinel.encode())
    journal = profile.with_suffix(".pending" if scenario == "crash" else ".rollback")
    records = json.loads(journal.read_bytes())
    for record in records.values():
        if isinstance(record, dict) and record.get("before"):
            assert_that(base64.b64decode(record["before"])).does_not_contain(
                sentinel.encode()
            )
    installed = load_profile(profile).receipts.get("fixture/tools", {}).get("paths", {})
    changed = target.read_text().replace(" 42", " 43")
    if scenario == "drift":
        changed = changed.replace(marker, "user-edited")
    target.write_text(changed)
    rollback(profile)
    assert_that(journal.exists()).is_false()
    if scenario == "drift":
        assert_that(capsys.readouterr().err).contains("config drift", name)
        assert_that(target.read_text()).contains("user-edited")
        assert_that(load_profile(profile).receipts).is_empty()
        assert_that(installed).is_not_empty()
        for relative in installed:
            assert_that((consumer / relative).exists()).is_false()
        for other in TARGETS[host].values():
            if other != name:
                assert_that((consumer / other).exists()).is_false()
        return
    if scenario == "remove":
        assert_that(target.read_text()).contains(marker)
    else:
        assert_that(target.read_text()).is_equal_to(foreign.replace(" 42", " 43"))
        status, _, error = run(capsys, "install", *args)
        assert_that(status).described_as(error).is_zero()
    assert_that(cli.main(["remove", "--global", "-a", host])).is_zero()
    assert_that(target.read_text()).is_equal_to(foreign.replace(" 42", " 43"))


@pytest.mark.parametrize("operation", ["rollback", "remove"])
@pytest.mark.parametrize(
    "scenario", ["edited", "foreign", "clean", "existing", "changed", "versionless"]
)
def test_cursor_hooks_version(
    consumer: Path,
    catalog: Path,
    capsys: pytest.CaptureFixture[str],
    operation: str,
    scenario: str,
) -> None:
    """Undo only an installer-created version that no remaining hooks need."""
    profile = _grant(consumer, catalog)
    target = consumer / ".cursor/hooks.json"
    versionless = '{"hooks":{"stop":[{"command":"stop.sh"}]}}'
    if scenario == "versionless":
        target.parent.mkdir(exist_ok=True)
        target.write_text(versionless)
    if scenario == "existing":
        target.parent.mkdir(exist_ok=True)
        target.write_text('{"version":1}')
    status, _, error = run(
        capsys,
        "install",
        "--global",
        "--artifacts",
        str(catalog),
        "--bundle",
        "tools",
        "-a",
        "cursor",
        "--mode",
        "user-explode",
        "-y",
    )
    assert_that(status).described_as(error).is_zero()
    expected: dict[str, Any] = {"version": 1}
    if scenario == "edited":
        target.write_text(target.read_text().replace("start.sh", "edited.sh"))
        expected["hooks"] = json.loads(target.read_text())["hooks"]
    elif scenario == "foreign":
        data = json.loads(target.read_text())
        stop = [{"command": "stop.sh"}]
        data["hooks"]["stop"] = stop
        target.write_text(json.dumps(data))
        expected["hooks"] = {"stop": stop}
    elif scenario == "changed":
        target.write_text(target.read_text().replace('"version":1', '"version":2'))
        expected["version"] = 2

    if operation == "rollback":
        rollback(profile)
    else:
        assert_that(cli.main(["remove", "--global", "-a", "cursor"])).is_zero()
    if scenario == "versionless":
        assert_that(target.read_text()).is_equal_to(versionless)
    elif scenario == "clean":
        assert_that(target.exists()).is_false()
    else:
        assert_that(json.loads(target.read_text())).is_equal_to(expected)


@pytest.mark.parametrize("crash", [False, True])
def test_rename_with_config_recovery(
    consumer: Path,
    catalog: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    crash: bool,
) -> None:
    """One generation must restore both the skill spelling and shared config."""
    import yaml

    from ai_skills_engine.install import delivery

    profile = _grant(consumer, catalog)
    root = catalog.parent / "source"
    manifest = root / "ai-skills.yaml"
    doc = yaml.safe_load(manifest.read_text())
    skill = root / "skills/demo/SKILL.md"
    skill.parent.mkdir(parents=True)
    package = doc["packages"][0]
    server = package["capabilities"][1]
    package["capabilities"] = [{"id": "demo", "path": "skills/demo"}]
    first = root.parent / "first"
    second = root.parent / "second"
    for name, destination in (("demo", first), ("Demo", second)):
        skill.write_text(f"---\nname: {name}\ndescription: Demo skill.\n---\n# Demo\n")
        if name == "Demo":
            package["capabilities"].append(server)
        manifest.write_text(dump_document(doc))
        bake_fixture(root=root, destination=destination)

    status, _, error = run(
        capsys, "install", "--global", "--artifacts", str(first), "-a", "codex", "-y"
    )
    assert_that(status).described_as(error).is_zero()
    before = profile.read_bytes()
    target = consumer / ".codex/config.toml"
    skills = consumer / ".codex/skills"
    update = ["update", "--global", "--artifacts", str(second)]
    write = delivery._write

    def interrupt(path: Path, data: Any) -> None:
        write(path, data)
        if path == target:
            raise OSError("interrupted")

    with monkeypatch.context() as patch:
        if crash:
            patch.setattr(delivery, "_write", interrupt)
            patch.setattr(delivery, "_restore", lambda *_args, **_kwargs: None)
        status, _, error = run(capsys, *update)
        assert_that(status).described_as(error).is_equal_to(int(crash))
    assert_that([p.name for p in skills.iterdir()]).contains_only("Demo")
    assert_that(target.read_text()).contains("example-cli")
    if crash:
        monkeypatch.setattr(
            delivery, "_configs", lambda *_: pytest.fail("planned config")
        )
        status, _, error = run(capsys, *update)
        assert_that(status).is_equal_to(1)
        assert_that(error).contains("interrupted transaction")
    rollback(profile)
    assert_that([p.name for p in skills.iterdir()]).contains_only("demo")
    assert_that((skills / "demo/SKILL.md").read_text()).contains("name: demo")
    assert_that(target.exists()).is_false()
    assert_that(profile.read_bytes()).is_equal_to(before)


@pytest.mark.parametrize("ending", ["", "\n"])
def test_restore_table_position_after_foreign_edit(ending: str) -> None:
    """Changing an earlier user setting must not shift a restored server."""
    original = '# mine\nmodel = "x"' + ending
    config = Config("config.toml", original.encode(), [])
    for name in ("x", "y"):
        config.put(
            host="codex",
            owner=f"example/shared:integration/{name}",
            package=name,
            key=name,
            value={"command": name},
            hook=False,
            rules=[],
        )
    config.retire(set())
    updated = Config(config.name, config.render(), config.claims)
    updated.retire({("x", "codex")})
    changed = updated.text.replace('model = "x"', 'model = "longer"')
    restored = Config(config.name, changed.encode(), updated.claims)
    restored.restore(updated.journal(0o600), partial=False)
    assert_that(restored.text).is_equal_to(
        config.text.replace('model = "x"', 'model = "longer"')
    )
    recovered = Config(config.name, restored.render(), [])
    recovered.restore(restored.journal(0o600), partial=False)
    assert_that(recovered.text).is_equal_to(changed)


@pytest.mark.parametrize("ending", ["", "\n"])
def test_restore_table_ignores_headers_in_strings(ending: str) -> None:
    """A multiline value cannot impersonate the missing predecessor."""
    value = {"command": "x"}
    block = "\n" + table("x", value)
    following = "\n" + table("y", {"command": "y"})
    original = '[profiles.mine]\nmodel = "x"\n' + block + following
    _, neighbours = edit_table(original, "x", value, None)
    prefix = 'note = """\n[profiles.mine]\n"""\n[other]\nkey = 1' + ending
    restored, _ = edit_table(prefix + following, "x", None, value, neighbours)
    assert_that(restored).is_equal_to(prefix + block + following)
