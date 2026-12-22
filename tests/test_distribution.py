"""Release transport parity, policy boundaries and managed user transactions."""

import hashlib
import io
import json
import os
import socket
import tarfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from artifact_helpers import bake_fixture, tar_files
from assertpy import assert_that
from install_helpers import GOLDEN_DIGEST, forbid_resolution, profile_path

from ai_skills_engine import cli
from ai_skills_engine.artifacts.format import canonical_tar
from ai_skills_engine.install import attestation, transport
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import load_profile, write_profile
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.publish import catalog

pytest_plugins = ["artifact_helpers", "install_helpers"]
API = "apiVersion: ai-skills.dev/policy/v1\n"
VERSION = "0.0.0-fixture"
TAR = "fixture--tools.tar"
HELPER = ".cursor/skills/peer/_shared/fixture/shared/scripts/run.py"
MEMBER = "packages/fixture/tools/skill/" + HELPER.removeprefix(".cursor/skills/")


def test_no_network_and_managed_update_from_second_directory(
    consumer: Path,
    golden: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """No client, DNS or subprocess may be constructed for an offline file install."""
    policy = consumer / "policy.yaml"
    policy.write_text(API + "network: none\ntransports: {allow: [file]}\n")
    monkeypatch.setenv("AI_SKILLS_POLICY", str(policy))
    forbid_resolution(monkeypatch)
    monkeypatch.setattr(socket, "getaddrinfo", Mock(side_effect=AssertionError))
    monkeypatch.setattr(transport, "_fetch", Mock(side_effect=AssertionError))
    assert_that(
        cli.main(
            ["install", "--global", "--from", f"file:{golden}", "-a", "cursor", "-y"]
        )
    ).is_zero()
    destination = consumer / ".cursor/skills/peer/SKILL.md"
    assert_that(destination.is_file()).is_true()
    second = consumer / "empty"
    second.mkdir()
    monkeypatch.chdir(second)
    assert_that(cli.main(["update", "--global"])).is_zero()
    record = load_profile(profile_path(consumer)).receipts["fixture/tools"]
    assert_that(record).contains_entry(
        {"transport": "file"},
        {"ref": str(golden)},
        {"version": VERSION},
        {"digest": GOLDEN_DIGEST},
    )
    assert_that(capsys.readouterr().out).contains(
        f"installed={VERSION} target={VERSION}"
    )
    before = profile_path(consumer).read_bytes()
    destination.write_text("local edits")
    assert_that(cli.main(["update", "--global"])).is_equal_to(1)
    assert_that(profile_path(consumer).read_bytes()).is_equal_to(before)
    assert_that(destination.read_text()).is_equal_to("local edits")


def test_rollback_restores_preimages(consumer: Path, golden: Path) -> None:
    """A later install must preserve the previous generation for rollback."""
    args = ["install", "--global", "--from", f"file:{golden}", "-y", "-a"]
    assert_that(cli.main([*args, "cursor"])).is_zero()
    before = profile_path(consumer).read_bytes()
    assert_that(cli.main([*args, "codex"])).is_zero()
    assert_that(cli.main(["rollback", "--global"])).is_zero()
    assert_that(profile_path(consumer).read_bytes()).is_equal_to(before)
    assert_that((consumer / ".cursor/skills/peer/SKILL.md").exists()).is_true()
    assert_that((consumer / ".codex/skills/peer/SKILL.md").exists()).is_false()


@pytest.mark.parametrize("kind", ["git", "release-asset", "npm", "file"])
def test_denied_precedes_source_io(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even bad pins must not cause registry discovery or local path inspection."""
    policy = Policy((("system", {"transports": {"allow": []}}),))
    for key in ("_registry", "_fetch", "_git", "TemporaryDirectory"):
        monkeypatch.setattr(transport, key, Mock(side_effect=AssertionError))
    with (
        pytest.raises(InstallError, match="policy-blocked"),
        transport.resolve(f"{kind}:unknown", policy),
    ):
        pytest.fail("unreachable")


@pytest.mark.parametrize("levels", [("any", "none"), ("none", "artifact-only")])
def test_network_is_monotonic(levels: tuple[str, str]) -> None:
    """Any source can veto remote access."""
    policy = Policy(tuple((level, {"network": level}) for level in levels))
    with pytest.raises(InstallError, match="network none"):
        policy.require_transport("npm")
    policy.require_transport("file")


@pytest.fixture
def release(golden: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Stub only the crypto boundary. Real verifier fixtures run in the Bun suite."""
    (tmp_path / "ai-skills.lock").write_text(
        json.dumps(
            {
                "lockVersion": 1,
                "packages": [{"id": "fixture/tools", "artifactDigest": GOLDEN_DIGEST}],
            }
        )
    )
    for name in (*catalog.COMMON, *catalog.PAYLOADS, TAR):
        path = golden / name
        if not path.exists():
            path.write_bytes(name.encode())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        (golden / (name + ".sha256")).write_text(f"{digest}  {name}\n")
        (golden / (name + ".sigstore.json")).write_text("signed")

    def check(*, path: Path, digest: str, origin: str, policy: Policy, tag: str) -> str:
        """Bind each fixture signature to the expected digest, identity and tag."""
        assert_that(tag).is_equal_to("v" + VERSION)
        assert_that(origin).is_equal_to("github.com/fixture/artifacts")
        assert_that((golden / (path.name + ".sha256")).read_text()).starts_with(
            digest[7:]
        )
        if (golden / (path.name + ".sigstore.json")).read_text() != "signed":
            raise InstallError("invalid signature")
        return "verified"

    monkeypatch.setattr(attestation, "verify_subject", check)
    monkeypatch.setattr(catalog, "verify_subject", check)
    return golden


@pytest.mark.parametrize("damage", [TAR, "launcher.tgz.sigstore.json"])
def test_refuse_before_output(damage: str, release: Path, tmp_path: Path) -> None:
    """A bad artifact or runtime signature prevents publication of any files."""
    (release / damage).write_bytes(b"changed")
    output = tmp_path / "out"
    with pytest.raises(InstallError, match="digest mismatch|invalid signature"):
        catalog.publish(
            directory=release,
            output=output,
            transport="npm",
            tag="v" + VERSION,
            root=tmp_path,
            policy=Policy(),
        )
    assert_that(output.exists()).is_false()


def test_four_transports_share_one_generation(
    release: Path, tmp_path: Path, consumer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Install each projection and compare real receipts and transported bytes."""
    for kind in ("git", "file", "release-asset", "npm"):
        output = tmp_path / kind
        catalog.publish(
            directory=release,
            output=output,
            transport=kind,
            tag="v" + VERSION,
            root=tmp_path,
            policy=Policy(),
        )
        directory = output / "artifacts" if kind == "git" else output
        for name in (TAR, "index.json", "LICENSE", "NOTICE.md"):
            for suffix in catalog.SUFFIXES:
                assert_that((directory / (name + suffix)).read_bytes()).is_equal_to(
                    (release / (name + suffix)).read_bytes()
                )
        if kind in ("file", "release-asset"):
            assert_that((output / "SHA256SUMS").read_text()).contains(*catalog.PAYLOADS)
    manifest = json.loads((tmp_path / "npm/package.json").read_bytes())
    assert_that(manifest).does_not_contain_key("dependencies", "scripts")
    assert_that(manifest["aiSkills"]["packages"]).is_equal_to(
        {"fixture/tools": GOLDEN_DIGEST}
    )
    for host in ("cursor", "claude"):
        assert_that(
            (tmp_path / f"git/.{host}-plugin/marketplace.json").exists()
        ).is_true()
    assert_that(
        (tmp_path / "git/plugins/tools/skills/peer/SKILL.md").is_file()
    ).is_true()
    if os.name != "nt":
        helper = tmp_path / "git/plugins/tools" / HELPER.removeprefix(".cursor/")
        assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o755)
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as stream:
        stream.add(tmp_path / "npm", arcname="package")
    fetch = Mock(return_value=archive.getvalue())
    monkeypatch.setattr(transport, "_fetch", fetch)
    monkeypatch.setattr(
        transport,
        "_git",
        lambda url, tag, root: transport._unpack(archive.getvalue(), root),
    )
    (consumer / ".npmrc").write_text(
        "@fixture:registry=https://mirror.example/catalog/\n"
    )
    policy = consumer / "policy.yaml"
    policy.write_text(API + "network: artifact-only\n")
    monkeypatch.setenv("AI_SKILLS_POLICY", str(policy))
    for i, locator in enumerate(
        (
            f"file:{tmp_path/'file'}",
            f"npm:@fixture/data@{VERSION}",
            f"git:https://mirror.example/repo@v{VERSION}",
            f"release-asset:fixture/artifacts@v{VERSION}",
        )
    ):
        path = consumer / f"selection-{i}.yaml"
        assert_that(
            cli.main(
                [
                    "install",
                    "--from",
                    locator,
                    "--profile",
                    str(path),
                    "--global",
                    "-a",
                    "cursor",
                    "-y",
                ]
            )
        ).is_zero()
        assert_that(load_profile(path).artifacts["fixture/tools"]).is_equal_to(
            GOLDEN_DIGEST
        )
        assert_that(cli.main(["rollback", "--profile", str(path)])).is_zero()
    assert_that([call.args[0] for call in fetch.call_args_list]).is_equal_to(
        [
            f"https://mirror.example/catalog/@fixture/data/-/data-{VERSION}.tgz",
            f"https://github.com/fixture/artifacts/releases/download/v{VERSION}/catalog.tgz",
        ]
    )


def test_packaged_default_is_local_and_tracks_release(
    release: Path,
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A pinned global install never consults a checkout or floating registry."""
    (consumer / ".cursor").mkdir()
    monkeypatch.setenv("_AI_SKILLS_SOURCE", f"npm:{transport.ARTIFACTS}@{VERSION}")
    monkeypatch.setenv("_AI_SKILLS_CATALOG", str(release))
    monkeypatch.setattr(transport, "_fetch", Mock(side_effect=AssertionError))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    assert_that(cli.main(["install", "--global"])).is_zero()
    second = consumer / "other"
    second.mkdir()
    monkeypatch.chdir(second)
    assert_that(cli.main(["list"])).is_zero()
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(capsys.readouterr().out).contains(
        f"installed={VERSION} target={VERSION}"
    )
    record = load_profile(profile_path(consumer)).receipts["fixture/tools"]
    assert_that(record).contains_entry(
        {"transport": "npm"}, {"defaultSource": True}, {"version": VERSION}
    )
    assert_that((consumer / ".cursor/skills/peer/SKILL.md").is_file()).is_true()
    monkeypatch.setenv("_AI_SKILLS_SOURCE", f"npm:{transport.ARTIFACTS}@1.0.0")
    assert_that(cli.main(["update", "--global"])).is_equal_to(1)
    assert_that(
        load_profile(profile_path(consumer)).receipts["fixture/tools"]
    ).is_equal_to(record)


def test_failed_write_restores_files_and_profile(
    golden: Path, consumer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failure at the profile commit point must undo destination writes."""
    from ai_skills_engine.atomic_write import atomic_write as write

    def fail_commit(*, path: Path, data: bytes, mode: int = 0o644) -> None:
        """Simulate a failed final rename."""
        if path == profile_path(consumer):
            raise OSError("simulated failed rename")
        write(path=path, data=data, mode=mode)

    monkeypatch.setattr("ai_skills_engine.install.delivery.atomic_write", fail_commit)
    assert_that(
        cli.main(
            ["install", "--global", "--from", f"file:{golden}", "-a", "cursor", "-y"]
        )
    ).is_equal_to(1)
    assert_that(profile_path(consumer).exists()).is_false()
    assert_that(list(consumer.rglob("SKILL.md"))).is_empty()


def test_list_explicit_artifacts_without_scope(
    consumer: Path, golden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Listing an explicit directory never requires an installed launcher."""
    assert_that(cli.main(["list", "--artifacts", str(golden)])).is_zero()
    assert_that(capsys.readouterr().out).contains("fixture/tools", VERSION)
    assert_that(profile_path(consumer).exists()).is_false()


def test_refused_rollback_keeps_completed_journal(consumer: Path, golden: Path) -> None:
    """A preflight refusal is not an interrupted write."""
    args = ["install", "--global", "--from", f"file:{golden}", "-y", "-a", "cursor"]
    assert_that(cli.main(args)).is_zero()
    skill = consumer / ".cursor/skills/peer/SKILL.md"
    original = skill.read_bytes()
    skill.write_bytes(b"edited")
    assert_that(cli.main(["rollback", "--global"])).is_equal_to(1)
    assert_that(profile_path(consumer).with_suffix(".pending").exists()).is_false()
    assert_that(profile_path(consumer).with_suffix(".rollback").is_file()).is_true()
    skill.write_bytes(original)
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(cli.main(["rollback", "--global"])).is_zero()
    assert_that(skill.exists()).is_false()


def test_matching_unowned_files_are_not_silently_adopted(
    consumer: Path, golden: Path
) -> None:
    """An identical pre-existing file is still outside the managed receipt."""
    args = ["install", "--global", "--from", f"file:{golden}", "-y", "-a", "cursor"]
    assert_that(cli.main(args)).is_zero()
    skill = consumer / ".cursor/skills/peer/SKILL.md"
    original = skill.read_bytes()
    assert_that(cli.main(["rollback", "--global"])).is_zero()
    skill.write_bytes(original)
    assert_that(cli.main(args)).is_equal_to(1)
    assert_that(skill.read_bytes()).is_equal_to(original)
    assert_that(profile_path(consumer).exists()).is_false()


def test_targeted_update_preserves_other_sources(consumer: Path, golden: Path) -> None:
    """A second catalog need not list packages managed by the first one."""
    args = ["install", "--global", "--from", f"file:{golden}", "-y", "-a", "cursor"]
    assert_that(cli.main(args)).is_zero()
    path = profile_path(consumer)
    profile = load_profile(path)
    other = {
        **profile.receipts["fixture/tools"],
        "ref": "/other",
        "paths": {},
        "pathModes": {},
    }
    combined = replace(
        profile,
        artifacts={**profile.artifacts, "another/extra": GOLDEN_DIGEST},
        receipts={**profile.receipts, "another/extra": other},
    )
    write_profile(path, combined)
    assert_that(cli.main(["update", "--global", "--bundle", "tools"])).is_zero()
    assert_that(load_profile(path)).is_equal_to(combined)


def test_explicit_artifacts_env_wins_over_launcher(
    golden: Path, consumer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An explicit local directory supersedes the packaged default catalog."""
    monkeypatch.setenv("_AI_SKILLS_SOURCE", f"npm:{transport.ARTIFACTS}@1.2.3")
    monkeypatch.setenv("_AI_SKILLS_CATALOG", str(consumer / "missing"))
    monkeypatch.setenv("AI_SKILLS_ARTIFACTS", str(golden))
    monkeypatch.setattr(transport, "_fetch", Mock(side_effect=AssertionError))
    assert_that(cli.main(["install", "--global", "-a", "cursor", "-y"])).is_zero()
    record = load_profile(profile_path(consumer)).receipts["fixture/tools"]
    assert_that(record).contains_entry(
        {"transport": "file"}, {"ref": str(golden)}, {"defaultSource": False}
    )


@pytest.mark.parametrize("variable", ["npm_config_registry", "NPM_CONFIG_REGISTRY"])
def test_registry_environment_overrides_file_defaults(
    consumer: Path, monkeypatch: pytest.MonkeyPatch, variable: str
) -> None:
    """Environment beats file defaults while a scope-specific route stays scoped."""
    monkeypatch.delenv("npm_config_registry", raising=False)
    monkeypatch.delenv("NPM_CONFIG_REGISTRY", raising=False)
    monkeypatch.setenv(variable, "https://env.example/")
    monkeypatch.setenv("NPM_CONFIG_USERCONFIG", str(consumer / ".npmrc"))
    (consumer / ".npmrc").write_text("registry=https://user.example/\n")
    Path(".npmrc").write_text(
        "registry=https://project.example/\n@org:registry=https://scoped.example/\n"
    )
    assert_that(transport._registry("@other")).is_equal_to("https://env.example")
    assert_that(transport._registry("@org")).is_equal_to("https://scoped.example")


@pytest.mark.parametrize(
    "entry",
    [
        'lgtm-hq = "https://mirror.example/"',
        'lgtm-hq = { url = "https://mirror.example/" }',
        '"@lgtm-hq" = "https://mirror.example/"',
    ],
)
def test_registry_reads_bunfig_bare_and_prefixed_scopes(
    consumer: Path, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    """Bun's [install.scopes] works with or without a leading @."""
    monkeypatch.delenv("npm_config_registry", raising=False)
    monkeypatch.delenv("NPM_CONFIG_REGISTRY", raising=False)
    monkeypatch.setenv("NPM_CONFIG_USERCONFIG", str(consumer / ".npmrc"))
    (consumer / ".bunfig.toml").write_text(
        '[install.scopes]\n"@lgtm-hq" = "https://home.example/"\n',
        encoding="utf-8",
    )
    Path("bunfig.toml").write_text(
        f"[install.scopes]\n{entry}\n",
        encoding="utf-8",
    )
    assert_that(transport._registry("@lgtm-hq")).is_equal_to("https://mirror.example")


def test_managed_source_honors_request_bundle(consumer: Path) -> None:
    """Direct Request(bundle=...) updates narrow source selection to that bundle."""
    from ai_skills_engine.install.managed import _source
    from ai_skills_engine.install.plan import Command, Request
    from ai_skills_engine.install.profile import Profile

    tools_ref = str(consumer / "tools-catalog")
    other_ref = str(consumer / "other-catalog")
    profile = Profile(
        artifacts={
            "fixture/tools": "sha256:" + "a" * 64,
            "fixture/other": "sha256:" + "b" * 64,
        },
        receipts={
            "fixture/tools": {
                "transport": "file",
                "ref": tools_ref,
                "defaultSource": False,
            },
            "fixture/other": {
                "transport": "file",
                "ref": other_ref,
                "defaultSource": False,
            },
        },
    )
    request = Request(
        command=Command.UPDATE,
        artifacts=consumer,
        profile_path=profile_path(consumer),
        repo_root=consumer,
        bundle="tools",
    )
    source, default = _source(request, profile, explicit=None)
    assert_that(source).is_equal_to(f"file:{tools_ref}")
    assert_that(default).is_false()


def test_frozen_update_rejects_mixed_default_sources(
    consumer: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Frozen updates reject mixed default releases instead of picking one."""
    from ai_skills_engine.install.errors import InstallError
    from ai_skills_engine.install.managed import _source
    from ai_skills_engine.install.plan import Command, Request
    from ai_skills_engine.install.profile import Profile

    monkeypatch.setenv("_AI_SKILLS_SOURCE", f"npm:{transport.ARTIFACTS}@2.0.0")
    profile = Profile(
        artifacts={
            "fixture/tools": "sha256:" + "a" * 64,
            "fixture/other": "sha256:" + "b" * 64,
        },
        receipts={
            "fixture/tools": {
                "transport": "npm",
                "ref": f"{transport.ARTIFACTS}@1.0.0",
                "defaultSource": True,
            },
            "fixture/other": {
                "transport": "npm",
                "ref": f"{transport.ARTIFACTS}@1.1.0",
                "defaultSource": True,
            },
        },
    )
    frozen = Request(
        command=Command.UPDATE,
        artifacts=consumer,
        profile_path=profile_path(consumer),
        repo_root=consumer,
        frozen=True,
    )
    with pytest.raises(InstallError, match="multiple sources"):
        _source(frozen, profile, explicit=None)
    unfrozen = Request(
        command=Command.UPDATE,
        artifacts=consumer,
        profile_path=profile_path(consumer),
        repo_root=consumer,
        frozen=False,
    )
    source, default = _source(unfrozen, profile, explicit=None)
    assert_that(source).is_equal_to(f"npm:{transport.ARTIFACTS}@2.0.0")
    assert_that(default).is_true()


def test_remove_selected_host_and_last_bundle(consumer: Path, golden: Path) -> None:
    """Narrow ownership on partial removal and restore the final pin on rollback."""
    install = ["install", "--global", "--artifacts", str(golden), "-y"]
    assert_that(cli.main([*install, "-a", "cursor", "-a", "codex"])).is_zero()
    path = profile_path(consumer)
    cursor = consumer / ".cursor/skills/peer/SKILL.md"
    codex = consumer / ".codex/skills/peer/SKILL.md"
    extra = cursor.with_name("local.md")
    extra.write_text("unowned")
    remove = ["remove", "--global", "--bundle", "tools", "-a", "cursor"]
    before = path.read_bytes()
    assert_that(cli.main([*remove, "--dry-run"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(before)
    assert_that(cursor.is_file()).is_true()
    assert_that(cli.main(remove)).is_zero()
    assert_that(cursor.exists()).is_false()
    assert_that(extra.read_text()).is_equal_to("unowned")
    record = load_profile(path).receipts["fixture/tools"]
    assert_that(record["hosts"]).is_equal_to(["codex"])
    assert_that(all(key.startswith(".codex/") for key in record["paths"])).is_true()
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(cursor.exists()).is_false()
    previous = path.read_bytes()
    assert_that(cli.main(["remove", "--global", "-a", "codex"])).is_zero()
    assert_that(load_profile(path).artifacts).is_empty()
    assert_that(load_profile(path).receipts).is_empty()
    assert_that(codex.exists()).is_false()
    codex.write_text("new file")
    assert_that(cli.main(["rollback"])).is_equal_to(1)
    assert_that(codex.read_text()).is_equal_to("new file")
    codex.unlink()
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(previous)
    assert_that(codex.is_file()).is_true()


@pytest.mark.parametrize("damage", ["edited", "missing", "link"])
def test_remove_preflights_every_file(
    consumer: Path, golden: Path, damage: str
) -> None:
    """A changed destination must leave every host and the receipt untouched."""
    install = ["install", "--global", "--artifacts", str(golden), "-y"]
    assert_that(cli.main([*install, "-a", "cursor", "-a", "codex"])).is_zero()
    path = profile_path(consumer)
    before = path.read_bytes()
    cursor = consumer / ".cursor/skills/peer/SKILL.md"
    codex = consumer / ".codex/skills/peer/SKILL.md"
    cursor.unlink()
    if damage == "edited":
        cursor.write_text("edited")
    if damage == "link":
        cursor.symlink_to(codex)
    assert_that(cli.main(["remove", "--global", "--bundle", "tools"])).is_equal_to(1)
    assert_that(codex.is_file()).is_true()
    assert_that(path.read_bytes()).is_equal_to(before)
    assert_that(path.with_suffix(".pending").exists()).is_false()


def _gateway(home: Path, *, receipt: bool, linked: bool) -> Path:
    """Stage v0.33.0 global explode ownership with its original raw digests."""
    root = home / ".cursor/skills"
    skill = root / "peer"
    store = home / ".agents/skills/peer"
    if linked:
        store.mkdir(parents=True)
        root.mkdir(parents=True)
        skill.symlink_to(store, target_is_directory=True)
    else:
        skill.mkdir(parents=True)
    file = skill / "SKILL.md"
    file.write_bytes(b"old gateway bytes")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    paths = {
        str((store if linked else skill) / file.name): {
            "owner": "tools",
            "hash": digest,
            "previousHash": None,
        }
    }
    if linked:
        paths[str(skill)] = {
            "owner": "tools",
            "previousHash": None,
            "hash": hashlib.sha256(f"symlink:{store}".encode()).hexdigest(),
        }
    entry = {
        "vendor": "fixture",
        "repo": "fixture/artifacts",
        "sha": "v0.33.0",
        "version": "0.33.0",
        "installedAt": "2026-07-10T17:00:00.000Z",
        "projector": "explode",
        "skills": ["peer"],
        "agents": {
            "cursor": {
                "projector": "explode",
                "root": str(root),
                "files": {"peer/SKILL.md": digest},
            }
        },
    }
    record = {
        "version": 1 if receipt else 2,
        "scope": "global",
        "gatewayVersion": "0.33.0",
        "plugins": {"tools": entry},
    }
    path = home / ".ai-skills/lock.json"
    path.parent.mkdir(parents=True)
    if receipt:
        path.write_text("stale lock must be ignored")
        state = Path(os.environ.get("AI_SKILLS_STATE_DIR") or home / ".ai-skills/state")
        path = state / "user/receipt.json"
        path.parent.mkdir(parents=True)
        record.update(root=str(home.resolve()), generation=1, txn="test", paths=paths)
    path.write_text(json.dumps(record))
    return path


@pytest.mark.parametrize("command", ["install", "update"])
@pytest.mark.parametrize("receipt", [True, False])
@pytest.mark.parametrize("linked", [True, False])
def test_gateway_upgrade_once(
    consumer: Path,
    release: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    receipt: bool,
    linked: bool,
) -> None:
    """Upgrade verified gateway bytes via either zero-flag command and undo safely."""
    legacy = _gateway(consumer, receipt=receipt, linked=linked)
    original = legacy.read_bytes()
    skill = consumer / ".cursor/skills/peer"
    path = profile_path(consumer)
    monkeypatch.setenv("_AI_SKILLS_SOURCE", f"npm:{transport.ARTIFACTS}@{VERSION}")
    monkeypatch.setenv("_AI_SKILLS_CATALOG", str(release))
    monkeypatch.setattr(transport, "_fetch", Mock(side_effect=AssertionError))
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    args = [command, "--global"]
    assert_that(cli.main([*args, "--dry-run"])).is_zero()
    assert_that(path.exists()).is_false()
    assert_that(cli.main(args)).is_zero()
    assert_that(skill.is_symlink()).is_false()
    assert_that((skill / "SKILL.md").read_bytes()).is_not_equal_to(b"old gateway bytes")
    record = load_profile(path).receipts["fixture/tools"]
    assert_that(record).contains_entry(
        {"transport": "npm"},
        {"version": VERSION},
        {"attestation": "verified"},
        {"digest": GOLDEN_DIGEST},
        {"hosts": ["cursor"]},
    )
    assert_that(cli.main(["rollback", "--global"])).is_zero()
    assert_that(path.exists()).is_false()
    assert_that(skill.is_symlink()).is_equal_to(linked)
    assert_that((skill / "SKILL.md").read_bytes()).is_equal_to(b"old gateway bytes")
    assert_that(cli.main(args)).is_zero()
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(cli.main(["remove", "--global", "-a", "cursor"])).is_zero()
    assert_that(cli.main(["update", "--global"])).is_equal_to(1)
    assert_that(cli.main(["install", "--global"])).is_zero()
    assert_that(legacy.read_bytes()).is_equal_to(original)
    if linked:
        store = consumer / ".agents/skills/peer/SKILL.md"
        assert_that(store.read_bytes()).is_equal_to(b"old gateway bytes")


@pytest.mark.parametrize(
    "damage", ["edited", "owner", "root", "native", "unsafe", "retarget"]
)
def test_gateway_import_refuses_untrusted_ownership(
    consumer: Path,
    golden: Path,
    damage: str,
) -> None:
    """An authoritative but unsafe receipt never falls through to the stale lock."""
    legacy = _gateway(consumer, receipt=True, linked=damage == "retarget")
    file = consumer / ".cursor/skills/peer/SKILL.md"
    record = json.loads(legacy.read_bytes())
    agent = record["plugins"]["tools"]["agents"]["cursor"]
    if damage == "edited":
        file.write_text("edited")
    elif damage == "owner":
        record["paths"][str(file)]["owner"] = "other"
    elif damage == "native":
        agent["projector"] = "native"
    elif damage == "root":
        agent["root"] = str(consumer)
    elif damage == "unsafe":
        agent["files"] = {"../peer/SKILL.md": "0" * 64}
    else:
        file.parent.unlink()
        file.parent.symlink_to(consumer / ".agents/skills", target_is_directory=True)
    legacy.write_text(json.dumps(record))
    assert_that(
        cli.main(["update", "--global", "--artifacts", str(golden)])
    ).is_equal_to(1)
    assert_that(profile_path(consumer).exists()).is_false()
    assert_that(file.parent.is_symlink()).is_equal_to(damage == "retarget")


def test_gateway_link_restored_after_failed_import(
    consumer: Path, golden: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A failed commit must put back the original link before releasing the lock."""
    from ai_skills_engine.atomic_write import atomic_write as write

    _gateway(consumer, receipt=True, linked=True)
    skill = consumer / ".cursor/skills/peer"
    target = skill.readlink()

    def fail_commit(*, path: Path, data: bytes, mode: int = 0o644) -> None:
        """Fail after detaching the skill and projecting its replacement."""
        if path == profile_path(consumer):
            raise OSError("failed profile write")
        write(path=path, data=data, mode=mode)

    monkeypatch.setattr("ai_skills_engine.install.delivery.atomic_write", fail_commit)
    assert_that(
        cli.main(["update", "--global", "--artifacts", str(golden)])
    ).is_equal_to(1)
    assert_that(skill.readlink()).is_equal_to(target)
    assert_that((skill / "SKILL.md").read_bytes()).is_equal_to(b"old gateway bytes")
    assert_that(profile_path(consumer).with_suffix(".pending").exists()).is_false()


def test_gateway_link_rollback_protects_new_files(consumer: Path, golden: Path) -> None:
    """Rollback cannot obscure a new user file by replacing its parent with a link."""
    _gateway(consumer, receipt=True, linked=True)
    skill = consumer / ".cursor/skills/peer"
    assert_that(cli.main(["update", "--global", "--artifacts", str(golden)])).is_zero()
    (skill / "new.md").write_text("keep")
    assert_that(cli.main(["rollback"])).is_equal_to(1)
    assert_that(skill.is_symlink()).is_false()
    assert_that((skill / "new.md").read_text()).is_equal_to("keep")
    assert_that((skill / "SKILL.md").exists()).is_true()
    assert_that(profile_path(consumer).with_suffix(".rollback").exists()).is_true()


@pytest.mark.parametrize("extra_path", ["notes.md", "extra/notes.md"])
def test_gateway_import_refuses_unrecorded_store_files(
    consumer: Path, golden: Path, extra_path: str
) -> None:
    """Refuse to detach a gateway skill link when the store holds user-added files."""
    _gateway(consumer, receipt=True, linked=True)
    skill = consumer / ".cursor/skills/peer"
    store = consumer / ".agents/skills/peer"
    extra = store / extra_path
    extra.parent.mkdir(parents=True, exist_ok=True)
    extra.write_text("user notes", encoding="utf-8")
    assert_that(
        cli.main(["update", "--global", "--artifacts", str(golden)])
    ).is_equal_to(1)
    assert_that(profile_path(consumer).exists()).is_false()
    assert_that(skill.is_symlink()).is_true()
    assert_that((skill / extra_path).read_text(encoding="utf-8")).is_equal_to(
        "user notes"
    )


@pytest.fixture
def shared_catalog(artifact_repo: Path, tmp_path: Path) -> Path:
    """Build two real archives that both include the peer skill and its helper."""
    manifest = artifact_repo / "ai-skills.yaml"
    document = read_document(manifest)
    cap = {
        "id": "extra",
        "path": "skills/extra",
        "requires": ["fixture/tools:skill/peer"],
    }
    document["packages"].append({"id": "extra", "capabilities": [cap]})
    document["exports"].append("extra")
    manifest.write_text(dump_document(document))
    directory = artifact_repo / "skills/extra"
    directory.mkdir()
    (directory / "SKILL.md").write_text(
        "---\nname: extra\ndescription: Another skill.\n---\n\n# Extra\n"
    )
    target = tmp_path / "built"
    bake_fixture(root=artifact_repo, destination=target)
    return target


def _install(directory: Path, *bundles: str) -> int:
    """Run the public managed install with an explicit package selection."""
    flags = [value for bundle in bundles for value in ("--bundle", bundle)]
    return cli.main(
        [
            "install",
            "--global",
            "--artifacts",
            str(directory),
            "-a",
            "cursor",
            "-y",
            *flags,
        ]
    )


@pytest.mark.parametrize("together", [True, False])
def test_shared_skill_lifetime(
    consumer: Path, shared_catalog: Path, together: bool
) -> None:
    """Each owner retains the same skill until its last managed removal."""
    if together:
        assert_that(_install(shared_catalog, "tools", "extra")).is_zero()
    else:
        assert_that(_install(shared_catalog, "tools")).is_zero()
        assert_that(_install(shared_catalog, "extra")).is_zero()
    path = profile_path(consumer)
    helper = consumer / HELPER
    original = helper.read_bytes()
    records = load_profile(path).receipts
    for package in ("fixture/tools", "fixture/extra"):
        assert_that(records[package]["paths"][HELPER]).is_equal_to(
            "sha256:" + hashlib.sha256(original).hexdigest()
        )
        assert_that(records[package]["pathModes"][HELPER]).is_equal_to(0o755)
    assert_that(cli.main(["update", "--global", "--bundle", "tools"])).is_zero()
    before = path.read_bytes()
    remove = ["remove", "--global", "--bundle"]
    assert_that(cli.main([*remove, "tools"])).is_zero()
    assert_that(helper.read_bytes()).is_equal_to(original)
    assert_that(load_profile(path).receipts).contains_only("fixture/extra")
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(before)
    assert_that(cli.main([*remove, "tools"])).is_zero()
    last = path.read_bytes()
    assert_that(cli.main([*remove, "extra"])).is_zero()
    assert_that(helper.exists()).is_false()
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(last)
    assert_that(helper.read_bytes()).is_equal_to(original)
    if os.name != "nt":
        assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o755)


def test_update_drops_only_one_shared_claim(
    consumer: Path, artifact_repo: Path, shared_catalog: Path
) -> None:
    """Rebuilding one package without its dependency leaves the other owner intact."""
    assert_that(_install(shared_catalog, "extra", "tools")).is_zero()
    path = profile_path(consumer)
    before = path.read_bytes()
    helper = consumer / HELPER
    original = helper.read_bytes()
    manifest = artifact_repo / "ai-skills.yaml"
    document = read_document(manifest)
    del document["packages"][1]["capabilities"][0]["requires"]
    manifest.write_text(dump_document(document))
    bake_fixture(root=artifact_repo, destination=shared_catalog)
    assert_that(cli.main(["update", "--global", "--bundle", "extra"])).is_zero()
    records = load_profile(path).receipts
    assert_that(records["fixture/extra"]["paths"]).does_not_contain_key(HELPER)
    assert_that(records["fixture/tools"]["paths"]).contains_key(HELPER)
    assert_that(helper.read_bytes()).is_equal_to(original)
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(before)


def _replace_helper(archive: Path, data: bytes, mode: int) -> None:
    """Give the test catalog a new helper and pin its canonical archive."""
    files = tar_files(archive)
    files[MEMBER] = data, mode
    raw = canonical_tar(files)
    archive.write_bytes(raw)
    archive.with_suffix(".tar.sha256").write_text(
        f"{hashlib.sha256(raw).hexdigest()}  {archive.name}\n"
    )


@pytest.mark.parametrize("change", ["bytes", "mode"])
@pytest.mark.parametrize("operation", ["together", "separate", "update"])
def test_shared_destination_collision(
    consumer: Path,
    shared_catalog: Path,
    capsys: pytest.CaptureFixture[str],
    change: str,
    operation: str,
) -> None:
    """An incompatible second projection never changes another owner's files."""
    path = profile_path(consumer)
    if operation != "together":
        assert_that(_install(shared_catalog, "tools")).is_zero()
    if operation == "update":
        assert_that(_install(shared_catalog, "extra")).is_zero()
    before = path.read_bytes() if path.exists() else None
    archive = shared_catalog / "fixture--extra.tar"
    data, mode = tar_files(archive)[MEMBER]
    _replace_helper(
        archive,
        data if change == "mode" else b"changed",
        0o644 if change == "mode" else mode,
    )
    if operation == "update":
        result = cli.main(["update", "--global", "--bundle", "extra"])
    elif operation == "separate":
        result = _install(shared_catalog, "extra")
    else:
        result = _install(shared_catalog, "extra", "tools")
    assert_that(result).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("destination collision")
    if before is None:
        assert_that(path.exists()).is_false()
        assert_that((consumer / HELPER).exists()).is_false()
    else:
        assert_that(path.read_bytes()).is_equal_to(before)
        assert_that((consumer / HELPER).read_bytes()).is_equal_to(data)


@pytest.mark.parametrize("duplicate", [True, False])
def test_import_shared_gateway_link_once(
    consumer: Path, shared_catalog: Path, duplicate: bool
) -> None:
    """A later-sorted gateway owner authorizes a single reversible detachment."""
    legacy = _gateway(consumer, receipt=True, linked=True)
    if duplicate:
        record = json.loads(legacy.read_bytes())
        record["plugins"]["extra"] = record["plugins"]["tools"]
        legacy.write_text(json.dumps(record))
    skill = consumer / ".cursor/skills/peer"
    target = skill.readlink()
    assert_that(_install(shared_catalog, "extra", "tools")).is_zero()
    assert_that(skill.is_symlink()).is_false()
    assert_that((consumer / HELPER).is_file()).is_true()
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(skill.readlink()).is_equal_to(target)
    assert_that((skill / "SKILL.md").read_bytes()).is_equal_to(b"old gateway bytes")


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
@pytest.mark.parametrize("new_data", [True, False])
def test_executable_helper_update_and_rollback(
    consumer: Path, golden: Path, new_data: bool
) -> None:
    """Preserve executable updates and roll back byte and mode-only changes."""
    assert_that(_install(golden, "tools")).is_zero()
    helper = consumer / HELPER
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o755)
    _replace_helper(golden / TAR, b"second version", 0o755)
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(helper.read_bytes()).is_equal_to(b"second version")
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o755)
    previous = profile_path(consumer).read_bytes()
    _replace_helper(
        golden / TAR, b"third version" if new_data else b"second version", 0o644
    )
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o644)
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(profile_path(consumer).read_bytes()).is_equal_to(previous)
    assert_that(helper.read_bytes()).is_equal_to(b"second version")
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o755)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_legacy_journal_defaults_to_regular_permissions(
    consumer: Path, golden: Path
) -> None:
    """Older journals omitted permissions and always wrote regular 0644 files."""
    _replace_helper(golden / TAR, b"old helper", 0o644)
    assert_that(_install(golden, "tools")).is_zero()
    assert_that(cli.main(["remove", "--global", "-a", "cursor"])).is_zero()
    journal = profile_path(consumer).with_suffix(".rollback")
    records = json.loads(journal.read_bytes())
    for record in records.values():
        del record["beforeMode"], record["afterMode"]
    journal.write_text(json.dumps(records))
    assert_that(cli.main(["rollback"])).is_zero()
    helper = consumer / HELPER
    assert_that(helper.read_bytes()).is_equal_to(b"old helper")
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o644)


def test_coordinated_shared_update_and_rollback(
    consumer: Path, artifact_repo: Path, shared_catalog: Path
) -> None:
    """All owners may advance together and roll back the file and both receipts."""
    assert_that(_install(shared_catalog, "tools", "extra")).is_zero()
    helper = consumer / HELPER
    original = helper.read_bytes()
    path = profile_path(consumer)
    before = path.read_bytes()
    source = artifact_repo / "shared/scripts/run.py"
    source.write_bytes(source.read_bytes() + b"\n# new version\n")
    bake_fixture(root=artifact_repo, destination=shared_catalog)
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(helper.read_bytes()).is_not_equal_to(original)
    expected = "sha256:" + hashlib.sha256(helper.read_bytes()).hexdigest()
    for receipt in load_profile(path).receipts.values():
        assert_that(receipt["paths"][HELPER]).is_equal_to(expected)
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(before)
    assert_that(helper.read_bytes()).is_equal_to(original)


@pytest.mark.skipif(os.name == "nt", reason="POSIX file modes")
def test_legacy_receipt_upgrade_restores_execute_bit(
    consumer: Path, golden: Path
) -> None:
    """Old receipts tracked only digests and their files were installed as 0644."""
    assert_that(_install(golden, "tools")).is_zero()
    path = profile_path(consumer)
    profile = load_profile(path)
    for record in profile.receipts.values():
        for name in record["paths"]:
            (consumer / name).chmod(0o644)
        del record["pathModes"]
    write_profile(path, profile)
    before = path.read_bytes()
    helper = consumer / HELPER
    assert_that(cli.main(["update", "--global"])).is_zero()
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o755)
    helper.chmod(0o600)
    assert_that(cli.main(["rollback"])).is_equal_to(1)
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o600)
    helper.chmod(0o755)
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(helper.stat().st_mode & 0o777).is_equal_to(0o644)
    assert_that(path.read_bytes()).is_equal_to(before)


@pytest.mark.parametrize("linked", [True, False])
def test_second_gateway_import_uses_current_shared_receipt(
    consumer: Path, shared_catalog: Path, linked: bool
) -> None:
    """A later import cannot re-detach a link or replay a superseded digest."""
    legacy = _gateway(consumer, receipt=True, linked=linked)
    record = json.loads(legacy.read_bytes())
    record["plugins"]["extra"] = record["plugins"]["tools"]
    legacy.write_text(json.dumps(record))
    assert_that(_install(shared_catalog, "tools")).is_zero()
    path = profile_path(consumer)
    first = path.read_bytes()
    skill = consumer / ".cursor/skills/peer"
    installed = (skill / "SKILL.md").read_bytes()
    assert_that(_install(shared_catalog, "extra")).is_zero()
    assert_that(load_profile(path).receipts).contains_only(
        "fixture/tools", "fixture/extra"
    )
    assert_that(cli.main(["rollback"])).is_zero()
    assert_that(path.read_bytes()).is_equal_to(first)
    assert_that(skill.is_symlink()).is_false()
    assert_that((skill / "SKILL.md").read_bytes()).is_equal_to(installed)
