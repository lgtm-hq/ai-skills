"""Lifecycle matrix for the bundled and checkout native delivery routes."""

import json
import os
import shutil
import subprocess  # nosec B404 - isolated engine and test repository
import sys
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from install_helpers import build_two_hop, profile_path

from ai_skills_engine import cli
from ai_skills_engine.install import delivery, native
from ai_skills_engine.install.profile import load_profile

pytest_plugins = ["install_helpers", "test_ingest_wheel", "test_trust"]
ROOT = Path(__file__).resolve().parents[1]
ROUTES = [("claude-code", "project"), ("claude-code", "user"), ("cursor", "user")]
matrix = pytest.mark.parametrize(("host", "scope"), ROUTES)


@pytest.fixture
def catalog(tmp_path: Path) -> list[str]:
    """Use a real artifact with only the portable skill in its filtered closure."""
    directory = build_two_hop(tmp_path / "source", tmp_path / "catalog")
    return [
        "--from",
        "file:" + str(directory),
        "--mode",
        "native-plugin",
        "-y",
        "--bundle",
        "z/tools",
        "--exclude",
        "package:x/tools",
        "--exclude",
        "package:y/tools",
        "--exclude",
        "capability:z/tools:skill/first",
        "--exclude",
        "capability:z/tools:skill/second",
        "--exclude",
        "capability:z/tools:skill/helper",
    ]


@pytest.fixture(autouse=True)
def isolated_host(
    consumer: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Expose only the fixture Claude executable, never the developer's CLI."""
    monkeypatch.setenv("USERPROFILE", str(consumer))
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS", raising=False)
    binary = tmp_path / "claude"
    binary.write_text(
        f"#!{sys.executable}\n" + (ROOT / "tests/fixtures/native_claude.py").read_text()
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))


@matrix
def test_lifecycle(
    host: str,
    scope: str,
    consumer: Path,
    catalog: list[str],
    tmp_path: Path,
) -> None:
    """Dry run, filtered install, idempotence, update, undo and guarded removal."""
    flags = ["--scope", scope]
    install = ["install", *flags, "-a", host, *catalog]
    path = native.scoped_path(profile_path(consumer), scope)
    assert_that(cli.main([*install, "--dry-run"])).is_zero()
    assert_that(list(consumer.rglob("*"))).is_empty()
    assert_that(cli.main(install)).is_zero()
    record = load_profile(path).receipts["z/tools"]
    assert_that(record).contains_entry({"scope": scope}, {"mode": "native-plugin"})
    skill = consumer / native.Adapter(host, scope).directory("z/tools") / "own/SKILL.md"
    original = skill.read_bytes()
    assert_that(
        [key for key in record["paths"] if key.endswith("SKILL.md")]
    ).is_equal_to([skill.relative_to(consumer).as_posix()])
    if host == "cursor":
        for kind in ("cursor", "claude"):
            manifest = skill.parents[2] / f".{kind}-plugin/plugin.json"
            assert_that(json.loads(manifest.read_bytes())["version"]).is_equal_to(
                record[host]
            )
    else:
        settings = (consumer if scope == "user" else Path.cwd()) / native.SETTINGS
        assert_that(json.loads(settings.read_bytes())["enabledPlugins"]).is_not_empty()
    journal = path.with_suffix(".rollback")
    previous = journal.read_bytes()
    assert_that(cli.main(["update", *flags])).is_zero()
    assert_that(journal.read_bytes()).is_equal_to(previous)

    def revise(_document: dict[str, Any], source: Path) -> None:
        """Change one selected file without a version bump."""
        target = source / "skills/own/SKILL.md"
        target.write_bytes(target.read_bytes() + b"\nRevision two\n")

    updated = build_two_hop(tmp_path / "next", tmp_path / "new", revise)
    assert_that(cli.main(["update", *flags, "--from", f"file:{updated}"])).is_zero()
    assert_that(skill.read_bytes()).is_not_equal_to(original)
    assert_that(cli.main(["rollback", *flags])).is_zero()
    assert_that(skill.read_bytes()).is_equal_to(original)
    remove = ["remove", *flags, "-a", host]
    skill.write_bytes(b"edited")
    assert_that(cli.main(remove)).is_equal_to(1)
    assert_that(skill.read_bytes()).is_equal_to(b"edited")
    skill.write_bytes(original)
    assert_that(cli.main(remove)).is_zero()
    assert_that(skill.exists()).is_false()
    assert_that(cli.main(["rollback", *flags])).is_zero()
    assert_that(skill.read_bytes()).is_equal_to(original)


@matrix
def test_pending_recovery(
    host: str,
    scope: str,
    catalog: list[str],
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Crash after registration but before profile publication, then restart."""
    path = native.scoped_path(profile_path(consumer), scope)
    flags = ["--scope", scope]
    install = ["install", *flags, "-a", host, *catalog]
    original = delivery._write

    def interrupt(target: Path, image: delivery._Image | None) -> None:
        """Leave the durable intent and the new host state behind."""
        if target == path:
            raise OSError("crash")
        original(target, image)

    def unavailable(*args: object, **kwargs: object) -> None:
        """Prevent immediate in-process compensation."""
        raise OSError("offline")

    with monkeypatch.context() as patch:
        patch.setattr(delivery, "_write", interrupt)
        patch.setattr(delivery, "_restore", unavailable)
        assert_that(cli.main(install)).is_equal_to(1)
    pending = path.with_suffix(".pending")
    assert_that(pending.exists()).is_true()
    assert_that(cli.main(install)).is_equal_to(1)
    journal = pending.read_bytes()
    records = json.loads(journal)
    key = next(name for name in records if name.endswith("/SKILL.md"))
    records[key]["before"] = "eA=="
    pending.write_text(json.dumps(records))
    assert_that(cli.main(["rollback", *flags])).is_equal_to(1)
    assert_that((consumer / key).exists()).is_true()
    pending.write_bytes(journal)
    assert_that(cli.main(["rollback", *flags])).is_zero()
    assert_that(
        (consumer / key).exists() or pending.exists() or path.exists()
    ).is_false()
    assert_that(cli.main(install)).is_zero()


@matrix
@pytest.mark.parametrize(
    "policy", ["provenance: {strict: true}", "hosts: {HOST: {modes: [user-explode]}}"]
)
def test_policy(
    host: str,
    scope: str,
    catalog: list[str],
    policy: str,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Scope changes cannot bypass user policy or promote an unverified cell."""
    path = profile_path(consumer)
    path.parent.mkdir(parents=True)
    path.write_text(
        "apiVersion: ai-skills.dev/selection/v1\npolicy:\n"
        "  apiVersion: ai-skills.dev/policy/v1\n  " + policy.replace("HOST", host)
    )
    install = ["install", "--scope", scope, "-a", host, *catalog]
    assert_that(cli.main(install)).is_equal_to(1)
    error = capsys.readouterr().err
    assert_that(error).contains("policy-blocked")
    if "strict" in policy:
        assert_that(error).contains("unverified", host, scope)
    assert_that(list(consumer.rglob("*.rollback"))).is_empty()


def test_cursor_refusals(
    consumer: Path,
    catalog: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A project drop has no loading route. User policy can also block imports."""
    install = ["install", "-a", "cursor", *catalog]
    assert_that(cli.main([*install, "--project"])).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("adapter-missing")
    monkeypatch.setenv("AI_SKILLS_CURSOR_ALLOW_LOCAL_PLUGIN_IMPORTS", "false")
    assert_that(cli.main(install)).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("policy-blocked")
    assert_that(list(consumer.rglob("*"))).is_empty()


@matrix
def test_foreign_content(
    host: str, scope: str, catalog: list[str], consumer: Path
) -> None:
    """Never import an adjacent hook or adopt an unowned plugin directory."""
    foreign = (
        consumer / native.Adapter(host, scope).base("z/tools") / "hooks/hooks.json"
    )
    foreign.parent.mkdir(parents=True)
    foreign.write_text("{}")
    assert_that(
        cli.main(["install", "--scope", scope, "-a", host, *catalog])
    ).is_equal_to(1)
    assert_that(foreign.read_text()).is_equal_to("{}")
    assert_that(list(consumer.rglob("*.pending"))).is_empty()


def test_tracked_settings(
    consumer: Path,
    catalog: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The CLI must never be allowed to rewrite tracked project settings."""
    (Path.cwd() / ".git").mkdir()

    def tracked(binary: str, *args: str, cwd: Path) -> bytes:
        """Require a scoped index lookup before any Claude mutation."""
        assert_that(binary).is_equal_to("git")
        assert_that(args).contains("ls-files", native.SETTINGS)
        assert_that(cwd).is_equal_to(Path.cwd())
        return b".claude/settings.json\0"

    monkeypatch.setattr(native, "_run", tracked)
    assert_that(
        cli.main(["install", "--project", "-a", "claude-code", *catalog])
    ).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("tracked")
    assert_that(list(consumer.rglob("*"))).is_empty()


@matrix
def test_published_equivalence(
    host: str,
    scope: str,
    catalog: list[str],
    consumer: Path,
    wheel_site: Path,
    tmp_path: Path,
) -> None:
    """Compare the isolated release entry point at identical consumer paths."""
    args = ["install", "--scope", scope, "-a", host, *catalog]
    path = native.scoped_path(profile_path(consumer), scope)

    def snapshot() -> dict[Path, tuple[bytes, int]]:
        """Include every source file, registration, cache, receipt and journal."""
        return {
            file: (file.read_bytes(), file.stat().st_mode)
            for root in (consumer, Path.cwd())
            for file in root.rglob("*")
            if file.is_file()
        }

    assert_that(cli.main(args)).is_zero()
    checkout = snapshot()
    assert_that(checkout).contains(path, path.with_suffix(".rollback"))
    for file in checkout:
        file.unlink()
    stage = tmp_path / "engine"
    shutil.copytree(wheel_site, stage / "lib")
    entry = stage / "__main__.py"
    shutil.copyfile(ROOT / "scripts/ci/npm/entry.py", entry)
    python = Path(sys.executable)
    if payload := os.getenv("AI_SKILLS_TEST_RUNTIME"):
        entry = Path(payload) / "engine/__main__.py"
        python = Path(payload) / "python/bin/python3"
    result = subprocess.run(  # nosec B603 - repository entrypoint and local fixture
        [str(python), "-I", "-B", str(entry), *args],
        env=dict(os.environ),
        capture_output=True,
        check=False,
        timeout=30,
    )
    assert_that(result.returncode).described_as(result.stderr.decode()).is_zero()
    assert_that(snapshot()).is_equal_to(checkout)


@matrix
def test_trust_filter(
    host: str,
    scope: str,
    executable_repo: Path,
    tmp_path: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Ungranted hooks and integrations never enter the generated plugin."""
    from artifact_helpers import bake_fixture

    skill = executable_repo / "skills/start/SKILL.md"
    skill.write_text(skill.read_text().replace("disable-model-invocation: true\n", ""))
    directory = tmp_path / "mixed"
    bake_fixture(root=executable_repo, destination=directory)
    args = [
        "install",
        "--scope",
        scope,
        "-a",
        host,
        "--artifacts",
        str(directory),
        "--mode",
        "native-plugin",
        "-y",
        "--json",
    ]
    assert_that(cli.main(args)).is_zero()
    removed = json.loads(capsys.readouterr().out)["removed"]
    assert_that(removed).is_equal_to(
        {
            "fixture/tools:integration/integration": "policy-blocked: trust-missing",
            "fixture/tools:lifecycle/lifecycle": "policy-blocked: trust-missing",
        }
    )
    for name in ("integration.json", "lifecycle.json", ".mcp.json", "hooks.json"):
        assert_that(list(consumer.rglob(name))).is_empty()


@pytest.mark.parametrize("stage", ["marketplace", "install"])
def test_failed_host_command(
    stage: str,
    consumer: Path,
    catalog: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Compensate even when Claude reports failure after mutating host state."""
    invoke = native._run
    failed = False

    def fail_once(binary: str, *args: str, cwd: Path) -> bytes:
        """Fail once after the selected step has persisted."""
        nonlocal failed
        result = invoke(binary, *args, cwd=cwd)
        if args[1] == stage and not failed:
            failed = True
            raise OSError("host failed after mutation")
        return result

    monkeypatch.setattr(native, "_run", fail_once)
    assert_that(cli.main(["install", "-a", "claude-code", *catalog])).is_equal_to(1)
    assert_that(failed).is_true()
    settings = json.loads((consumer / native.SETTINGS).read_bytes())
    assert_that(settings["enabledPlugins"]).is_empty()
    assert_that(settings["extraKnownMarketplaces"]).is_empty()
    assert_that(list(consumer.rglob("*.pending"))).is_empty()
    assert_that(profile_path(consumer).exists()).is_false()


def test_mixed_removal(consumer: Path, catalog: list[str]) -> None:
    """Targeted removal retains other native claims and can be undone."""
    install = ["install", "-a", "cursor", "-a", "claude-code", *catalog]
    assert_that(cli.main(install)).is_zero()
    path = profile_path(consumer)
    initial = path.read_bytes()
    assert_that(cli.main(["remove", "--global", "-a", "claude-code"])).is_zero()
    remaining = load_profile(path).receipts["z/tools"]
    assert_that(remaining["hosts"]).is_equal_to(["cursor"])
    assert_that(remaining["mode"]).is_equal_to("native-plugin")
    assert_that(remaining).does_not_contain("claude-code")
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(initial)


@pytest.mark.parametrize("target", ["registration", "cache", "marketplace"])
def test_edited_registration(
    consumer: Path,
    catalog: list[str],
    target: str,
) -> None:
    """Edited settings and caches cannot be detached on remove or rollback."""
    assert_that(cli.main(["install", "-a", "claude-code", *catalog])).is_zero()
    if target == "cache":
        edited = next((consumer / ".claude/plugins/cache").rglob("SKILL.md"))
        edited.write_text("changed")
    else:
        edited = consumer / native.SETTINGS
        settings = json.loads(edited.read_bytes())
        key = "extraKnownMarketplaces" if target == "marketplace" else "enabledPlugins"
        settings[key][next(iter(settings[key]))] = False
        edited.write_text(json.dumps(settings))
    original = edited.read_bytes()
    assert_that(cli.main(["remove", "--global", "-a", "claude-code"])).is_equal_to(1)
    assert_that(cli.main(["rollback"])).is_equal_to(1)
    assert_that(edited.read_bytes()).is_equal_to(original)
    assert_that(profile_path(consumer).exists()).is_true()


@matrix
def test_symlink(
    host: str,
    scope: str,
    consumer: Path,
    catalog: list[str],
    tmp_path: Path,
) -> None:
    """Never project a native tree through a redirected destination."""
    outside = tmp_path / "outside"
    outside.mkdir()
    root = consumer / native.ROOTS[host]
    root.parent.mkdir(parents=True)
    root.symlink_to(outside, target_is_directory=True)
    args = ["install", "--scope", scope, "-a", host, *catalog]
    assert_that(cli.main(args)).is_equal_to(1)
    assert_that(list(outside.iterdir())).is_empty()
    assert_that(list(consumer.rglob("*.pending"))).is_empty()


@matrix
def test_invocation_restrictions(
    host: str,
    scope: str,
    consumer: Path,
    catalog: list[str],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A user-only skill never becomes model-invocable on an unverified host."""

    def restrict(document: dict[str, Any], source: Path) -> None:
        """Keep two independent skills and restrict one of them."""
        for item in document["packages"][0]["capabilities"]:
            if item["id"] == "helper":
                del item["resources"]
        path = source / "skills/own/SKILL.md"
        path.write_text(
            path.read_text().replace(
                "---\n", "---\ndisable-model-invocation: true\n", 1
            )
        )

    updated = build_two_hop(tmp_path / "restricted", tmp_path / "changed", restrict)
    args = [*catalog[:-2]]
    args[1] = "file:" + str(updated)
    assert_that(
        cli.main(["install", "--scope", scope, "-a", host, *args, "--json"])
    ).is_zero()
    omitted = json.loads(capsys.readouterr().out)["omitted"]
    directory = consumer / native.Adapter(host, scope).directory("z/tools")
    skill = directory / "own/SKILL.md"
    if host == "cursor":
        assert_that(omitted[host]).contains("z/tools:skill/own")
        assert_that(skill.exists()).is_false()
    else:
        assert_that(omitted).is_empty()
        assert_that(skill.read_text()).contains("disable-model-invocation: true")
    assert_that((directory / "helper/SKILL.md").is_file()).is_true()
