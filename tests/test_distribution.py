"""Release transport parity, policy boundaries and managed user transactions."""

import hashlib
import io
import json
import socket
import tarfile
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock

import pytest
from assertpy import assert_that
from install_helpers import GOLDEN_DIGEST, forbid_resolution, profile_path

from ai_skills_engine import cli
from ai_skills_engine.install import attestation, transport
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.policy import Policy
from ai_skills_engine.install.profile import load_profile, write_profile
from ai_skills_engine.publish import catalog

pytest_plugins = ["install_helpers"]
API = "apiVersion: ai-skills.dev/policy/v1\n"
VERSION = "0.0.0-fixture"
TAR = "fixture--tools.tar"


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
    other = {**profile.receipts["fixture/tools"], "ref": "/other", "paths": {}}
    combined = replace(
        profile,
        artifacts={**profile.artifacts, "another/extra": GOLDEN_DIGEST},
        receipts={**profile.receipts, "another/extra": other},
    )
    write_profile(path, combined)
    assert_that(cli.main(["update", "--global", "--bundle", "tools"])).is_zero()
    assert_that(load_profile(path)).is_equal_to(combined)
