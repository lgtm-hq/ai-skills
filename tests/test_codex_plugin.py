"""Offline managed Codex transactions with real verified, filtered artifacts."""

import json
import os
import shutil
import subprocess  # nosec B404 - CompletedProcess for an offline CLI fixture
from datetime import date
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from assertpy import assert_that
from install_helpers import GOLDEN, build_two_hop, profile_path

from ai_skills_engine import cli
from ai_skills_engine.install.codex import envelope, host
from ai_skills_engine.install.profile import load_profile
from ai_skills_engine.parity import runtime
from ai_skills_engine.parity.contract import ENGINE

pytest_plugins = ["install_helpers"]
NATIVE = ["--mode", "native-plugin"]
REMOVE = ["remove", "--global", "-a", "codex"]
ROLLBACK = ["rollback", "--global"]
MIGRATE = ["doctor", "--migrate", "codex"]
KEY = "tools@ai-skills"


class Codex:
    """Emulate the measured local CLI including config and copied cache."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.commands: list[list[str]] = []
        self.failure = ""
        self.enabled = False
        self.market = False
        self.version = ""
        self.source = home / envelope.directory("z/tools")
        self.config = home / ".codex/config.toml"
        self.cache = home / host.CACHE / "tools"

    def save(self) -> None:
        """Simulate host-owned TOML writes while retaining unrelated settings."""
        self.config.parent.mkdir(exist_ok=True)
        text = 'model = "local"\n'
        if self.market:
            text += '[marketplaces.ai-skills]\nsource_type = "local"\n'
            text += f"source = {json.dumps(str(host.root()))}\n"
        if self.enabled:
            text += f'[plugins."{KEY}"]\nenabled = true\n'
        self.config.write_text(text)

    def invoke(
        self, argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        """Run the exact argv contract, optionally failing after mutation."""
        if argv == ["/fixture/codex", "--version"]:
            return subprocess.CompletedProcess(argv, 0, stdout=b"codex-cli 0.164.0")
        assert_that(argv[:2]).is_equal_to([os.path.abspath("/fixture/codex"), "plugin"])
        assert_that(argv[-1]).is_equal_to("--json")
        assert_that(kwargs.get("shell", False)).is_false()
        args = argv[2:-1]
        self.commands.append(args)
        result: dict[str, Any] = {"marketplaceName": "ai-skills"}
        if args == ["marketplace", "list"]:
            result = {"marketplaces": []}
        elif args == ["marketplace", "add", str(host.root())]:
            self.market = True
            result.update(installedRoot=str(host.root()), alreadyAdded=False)
        elif args == ["marketplace", "remove", "ai-skills"]:
            self.market = False
        elif args == ["add", KEY]:
            assert_that((self.home / ".codex/skills/own/SKILL.md").exists()).is_false()
            self.version = json.loads((self.source / envelope.MANIFEST).read_bytes())[
                "version"
            ]
            shutil.copytree(self.source, self.cache / self.version)
            self.enabled = True
            result.update(pluginId=KEY, version=self.version)
        elif args == ["remove", KEY]:
            shutil.rmtree(self.cache)
            self.enabled = False
            result.update(pluginId=KEY)
        elif args == ["list", "--marketplace", "ai-skills"]:
            result = {
                "installed": [
                    {
                        "name": "tools",
                        "marketplaceName": "ai-skills",
                        "pluginId": KEY,
                        "version": self.version,
                        "installed": self.enabled,
                        "enabled": self.enabled,
                        "source": {
                            "source": "local",
                            "path": str(self.source.resolve()),
                        },
                    }
                ]
            }
        else:
            pytest.fail(f"unexpected Codex arguments {args}")
        if args[0] != "list" and args != ["marketplace", "list"]:
            self.save()
        action = " ".join(args[:2]) if args[0] == "marketplace" else args[0]
        if self.failure == action:
            self.failure = ""
            raise subprocess.CalledProcessError(1, argv)
        if self.failure == "json-" + action:
            self.failure = ""
            return subprocess.CompletedProcess(argv, 0, stdout=b"ok")
        return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(result).encode())


@pytest.fixture
def catalog(tmp_path: Path) -> list[str]:
    """Build a catalog with independent skills and exclude the imported closure."""
    directory = build_two_hop(tmp_path / "source", tmp_path / "catalog")
    return [
        "install",
        "--global",
        "-y",
        "--artifacts",
        str(directory),
        "--bundle",
        "z/tools",
        "-a",
        "codex",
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


@pytest.fixture
def codex(
    consumer: Path, catalog: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Codex:
    """Qualify only an isolated matrix fixture. Never change published evidence."""
    binary = Codex(consumer)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.setenv("USERPROFILE", str(consumer))
    path = tmp_path / "data/parity.json"
    path.parent.mkdir()
    matrix = json.loads((ENGINE / "data/parity.json").read_bytes())
    cell = next(
        item
        for item in matrix["cells"]
        if item["evidence"] == "evidence/codex/skill-user-native-plugin.yaml"
    )
    cell.update(
        state="supported",
        tier="verified",
        lostFields=[],
        adapterDigest=matrix["adapterDigests"]["codex"],
    )
    path.write_text(json.dumps(matrix))
    monkeypatch.setattr(runtime, "ENGINE", tmp_path)
    clock = Mock(wraps=date)
    clock.today.return_value = date(2026, 12, 1)
    monkeypatch.setattr(runtime, "date", clock)
    monkeypatch.setattr(
        runtime,
        "product",
        lambda name: {
            "host": name,
            "interface": "cli",
            "os": "linux-x86_64",
            "version": "0.164.0",
        },
    )
    monkeypatch.setattr(shutil, "which", lambda name: "/fixture/codex")
    monkeypatch.setattr(subprocess, "run", binary.invoke)
    return binary


def test_native_lifecycle(codex: Codex, catalog: list[str]) -> None:
    """Filter before generating either envelope and recover both directions."""
    assert_that(cli.main([*catalog, "--dry-run"])).is_zero()
    assert_that(codex.source.exists()).is_false()
    assert_that(cli.main(catalog)).is_zero()
    assert_that(codex.commands[-3:]).is_equal_to(
        [
            ["marketplace", "add", str(host.root())],
            ["add", KEY],
            ["list", "--marketplace", "ai-skills"],
        ]
    )
    manifest = codex.source / envelope.MANIFEST
    market = codex.home / envelope.MARKET
    original = (manifest.read_bytes(), market.read_bytes())
    assert_that(json.loads(original[0])["skills"]).is_equal_to("./skills/")
    assert_that(json.loads(original[1])["plugins"][0]["source"]).is_equal_to(
        {"source": "local", "path": "./plugins/tools"}
    )
    assert_that(
        [item.name for item in (codex.source / "skills").iterdir()]
    ).is_equal_to(["own"])
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that((manifest.read_bytes(), market.read_bytes())).is_equal_to(original)
    assert_that(cli.main(REMOVE)).is_zero()
    assert_that(
        codex.enabled or codex.market or market.exists() or manifest.exists()
    ).is_false()
    assert_that(cli.main(ROLLBACK)).is_zero()
    assert_that((manifest.read_bytes(), market.read_bytes())).is_equal_to(original)
    assert_that(codex.enabled).is_true()


def test_migration(codex: Codex, catalog: list[str]) -> None:
    """The CLI must never see a loose and registered skill at the same time."""
    loose = codex.home / ".codex/skills/own/SKILL.md"
    assert_that(
        cli.main([*catalog, "--mode", "user-explode", "-a", "cursor"])
    ).is_zero()
    assert_that(loose.exists()).is_true()
    assert_that(cli.main(MIGRATE)).is_zero()
    assert_that(loose.exists()).is_false()
    assert_that((codex.home / ".cursor/skills/own/SKILL.md").is_file()).is_true()
    assert_that(codex.enabled).is_true()
    assert_that(cli.main(ROLLBACK)).is_zero()
    assert_that(loose.is_file()).is_true()
    assert_that(codex.enabled).is_false()


@pytest.mark.parametrize(
    "failure", ["marketplace add", "add", "list", "json-add", "json-list"]
)
def test_failed_registration(codex: Codex, catalog: list[str], failure: str) -> None:
    """Include CLI failures that already changed config or the cache."""
    codex.failure = failure
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(codex.enabled or codex.market or codex.cache.exists()).is_false()
    assert_that(profile_path(codex.home).exists()).is_false()
    assert_that(list(codex.home.rglob("SKILL.md"))).is_empty()


@pytest.mark.parametrize("failure", ["remove", "marketplace remove"])
def test_failed_remove(codex: Codex, catalog: list[str], failure: str) -> None:
    """Restore a plugin when a failed CLI already removed it."""
    assert_that(cli.main(catalog)).is_zero()
    codex.failure = failure
    assert_that(cli.main(REMOVE)).is_equal_to(1)
    assert_that(codex.market and codex.enabled).is_true()
    assert_that(cli.main(REMOVE)).is_zero()


def test_borrowed_marketplace(codex: Codex, catalog: list[str]) -> None:
    """Remove only registrations established by this transaction."""
    codex.market = True
    codex.save()
    assert_that(cli.main(catalog)).is_zero()
    assert_that(cli.main(REMOVE)).is_zero()
    assert_that(codex.market).is_true()
    assert_that(codex.commands).does_not_contain(["marketplace", "remove", "ai-skills"])


@pytest.mark.parametrize(
    "damage", ["cache", "config", "source", "marketplace", "link", "extra"]
)
def test_unowned_edits(codex: Codex, catalog: list[str], damage: str) -> None:
    """Neither removal nor rollback may delete an unowned or changed path."""
    assert_that(cli.main(catalog)).is_zero()
    before = len(codex.commands)
    if damage == "cache":
        (codex.cache / codex.version / envelope.MANIFEST).write_text("{}")
    elif damage == "config":
        codex.config.write_text(codex.config.read_text() + "setting = true\n")
    elif damage == "source":
        (codex.source / envelope.MANIFEST).write_text("bad")
    elif damage == "marketplace":
        (codex.home / envelope.MARKET).write_text("bad")
    elif damage == "link":
        (codex.source / "external").symlink_to(codex.config)
    else:
        (codex.source / "untracked").write_text("keep")
    for command in (REMOVE, ROLLBACK):
        assert_that(cli.main(command)).is_equal_to(1)
    assert_that(codex.commands).is_length(before)
    assert_that(codex.enabled).is_true()


@pytest.mark.parametrize("failure", ["marketplace list", "json-marketplace list"])
def test_probe_fallback(codex: Codex, catalog: list[str], failure: str) -> None:
    """A missing or malformed probe never promotes or silently overrides a flag."""
    codex.failure = failure
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    codex.failure = failure
    assert_that(cli.main(catalog)).is_zero()
    assert_that(load_profile(profile_path(codex.home)).modes["codex"]).is_equal_to(
        "user-explode"
    )


def test_policy_and_semantics(codex: Codex, catalog: list[str]) -> None:
    """Even a qualified fixture cannot widen invocation or bypass host policy."""
    assert_that(
        cli.main(
            [
                "install",
                "--global",
                "-a",
                "codex",
                "--artifacts",
                str(GOLDEN),
                *NATIVE,
                "-y",
            ]
        )
    ).is_equal_to(1)
    Path("ai-skills.yaml").write_text(
        "policy: {hosts: {codex: {modes: [user-explode]}}}"
    )
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(cli.main(catalog)).is_zero()
    assert_that(codex.commands).is_empty()


def test_no_live_qualification(
    consumer: Path, catalog: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Published partial evidence cannot permit native delivery or migration."""
    monkeypatch.setenv("PATH", "")
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(cli.main(catalog)).is_zero()
    assert_that(cli.main(MIGRATE)).is_equal_to(1)
    assert_that((consumer / ".codex/skills/own/SKILL.md").is_file()).is_true()


def test_changed_artifact(codex: Codex, catalog: list[str], tmp_path: Path) -> None:
    """A new pin must reload a changed snapshot and rollback the previous bytes."""

    def change(_document: dict[str, Any], source: Path) -> None:
        """Change a retained skill without changing the catalog version."""
        path = source / "skills/own/SKILL.md"
        path.write_text(path.read_text() + "\nSecond revision.\n")

    updated = build_two_hop(tmp_path / "next", tmp_path / "new", change)
    assert_that(cli.main(catalog)).is_zero()
    first = codex.version
    update = ["update", "--global", "--artifacts", str(updated)]
    codex.failure = "add"
    assert_that(cli.main(update)).is_equal_to(1)
    assert_that(codex.version).is_equal_to(first)
    assert_that(cli.main(update)).is_zero()
    assert_that(codex.version).is_not_equal_to(first)
    file = codex.cache / codex.version / "skills/own/SKILL.md"
    assert_that(file.read_text()).contains("Second revision.")
    assert_that(cli.main(ROLLBACK)).is_zero()
    assert_that(codex.version).is_equal_to(first)
    assert_that(file.exists()).is_false()


def test_interrupted_recovery(
    codex: Codex, catalog: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """If the host disappears during compensation, retry from the pending journal."""
    codex.failure = "list"
    invoke = codex.invoke

    def offline(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        """Simulate failure of the undo command before it changes anything."""
        if argv[2] == "remove":
            raise FileNotFoundError
        return invoke(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", offline)
    assert_that(cli.main(catalog)).is_equal_to(1)
    pending = profile_path(codex.home).with_suffix(".pending")
    assert_that(pending.is_file()).is_true()
    monkeypatch.setattr(subprocess, "run", invoke)
    assert_that(cli.main(ROLLBACK)).is_zero()
    assert_that(pending.exists() or codex.market or codex.enabled).is_false()


@pytest.mark.parametrize("reason", ["version", "digest", "partial", "community"])
def test_stale_route(
    codex: Codex, catalog: list[str], tmp_path: Path, reason: str
) -> None:
    """No registration when the host, adapter, state or tier is unqualified."""
    path = tmp_path / "data/parity.json"
    matrix = json.loads(path.read_bytes())
    cell = next(
        item
        for item in matrix["cells"]
        if item["evidence"] == "evidence/codex/skill-user-native-plugin.yaml"
    )
    if reason == "version":
        cell["versions"] = ">=0.165 <0.166"
    elif reason == "digest":
        cell["adapterDigest"] = "sha256:" + "0" * 64
    elif reason == "partial":
        cell.update(state="partial", lostFields=["invocation"])
    else:
        cell["tier"] = "community"
    path.write_text(json.dumps(matrix))
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(cli.main(catalog)).is_zero()
    assert_that(codex.commands).is_empty()
    assert_that((codex.home / ".codex/skills/own/SKILL.md").is_file()).is_true()


def test_project_no_io(codex: Codex, capsys: pytest.CaptureFixture[str]) -> None:
    """Refuse before probing the CLI or opening a catalog."""
    command = ["install", "--project", "-a", "codex", "--artifacts", "missing"]
    assert_that(cli.main([*command, *NATIVE])).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("repo-materialize")
    assert_that(codex.commands).is_empty()
    assert_that(profile_path(codex.home).exists()).is_false()


@pytest.mark.parametrize("name", ["tools", "foreign"])
def test_unowned_cache(codex: Codex, catalog: list[str], name: str) -> None:
    """Never claim an empty plugin directory or remove a foreign cached plugin."""
    foreign = codex.cache.parent / name
    foreign.mkdir(parents=True)
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(foreign.is_dir()).is_true()
    assert_that(codex.commands).is_equal_to([["marketplace", "list"]])


def test_unowned_marketplace(codex: Codex, catalog: list[str]) -> None:
    """An existing malformed envelope must not be overwritten."""
    path = codex.home / envelope.MARKET
    path.parent.mkdir(parents=True)
    path.write_text("invalid")
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(path.read_text()).is_equal_to("invalid")
    assert_that(codex.commands).is_equal_to([["marketplace", "list"]])


def test_external_registration_race(
    codex: Codex, catalog: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """An alreadyAdded response never grants ownership to the installing process."""

    def concurrent(
        argv: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        """Another process registers the same local marketplace first."""
        result = codex.invoke(argv, **kwargs)
        if argv[2:4] == ["marketplace", "add"]:
            result.stdout = b'{"marketplaceName":"ai-skills","alreadyAdded":true}'
        return result

    monkeypatch.setattr(subprocess, "run", concurrent)
    assert_that(cli.main(catalog)).is_equal_to(1)
    assert_that(codex.market).is_true()
    assert_that(codex.commands).does_not_contain(["marketplace", "remove", "ai-skills"])
    assert_that((codex.home / envelope.MARKET).exists()).is_false()


def test_linked_source(codex: Codex, catalog: list[str], tmp_path: Path) -> None:
    """A linked ancestor cannot redirect any managed writes."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (codex.home / ".ai-skills").symlink_to(outside, target_is_directory=True)
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(list(outside.iterdir())).is_empty()


def test_doctor_native_report(
    codex: Codex, catalog: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    """Report registration discovery without inferring invocation fidelity."""
    assert_that(cli.main(catalog)).is_zero()
    capsys.readouterr()
    args = ["doctor", "--report", "--host", "codex", "--json", "--yes"]
    assert_that(cli.main(args)).is_zero()
    report = json.loads(capsys.readouterr().out)
    assert_that(report[0]).contains_entry(
        {"mode": "native-plugin"}, {"observed": "discovered"}, {"state": "unverified"}
    )
    codex.failure = "list"
    assert_that(cli.main(args)).is_zero()
    assert_that(json.loads(capsys.readouterr().out)[0]["observed"]).is_equal_to(
        "absent"
    )


def test_unindexed_restriction() -> None:
    """An incomplete index cannot hide an invocation restriction in a skill."""
    from ai_skills_engine.install.codex.plugin import Adapter

    adapter = Adapter()
    data = b"---\nname: example\ndisable-model-invocation: true\n---\n"
    with pytest.raises(ValueError, match="unverified"):
        adapter.validate_skill("example/SKILL.md", data)
    with pytest.raises(ValueError, match="unlisted"):
        adapter.validate_skill("example/nested/SKILL.md", data)


def test_no_cli(
    codex: Codex, catalog: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing executable is a fallback for default mode only."""
    monkeypatch.setattr(shutil, "which", lambda _name: None)
    assert_that(cli.main([*catalog, *NATIVE])).is_equal_to(1)
    assert_that(cli.main(catalog)).is_zero()
    assert_that(codex.commands).is_empty()
    assert_that((codex.home / ".codex/skills/own/SKILL.md").is_file()).is_true()
