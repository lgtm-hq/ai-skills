"""Executable metadata, build diagnostics and the packaged sk consumer path."""

import io
import json
import os
import shutil
import subprocess  # nosec B404 - replace process entry points with a test failure
import tarfile
from pathlib import Path

import pytest
from artifact_helpers import bake_fixture, index_at
from assertpy import assert_that

from ai_skills_engine import cli
from ai_skills_engine.bake import vendor_plugins
from ai_skills_engine.commands.validate import run
from ai_skills_engine.install.profile import load_profile
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.trust.surface import launchers

pytest_plugins = ["artifact_helpers", "install_helpers"]
FIXTURES = Path(__file__).parent / "fixtures/trust"
CAP = "fixture/tools:integration/integration"


@pytest.fixture
def executable_repo(artifact_repo: Path) -> Path:
    """Add both executable roles to the real artifact fixture.

    Args:
        artifact_repo: Isolated author repository.

    Returns:
        Repository with hook and server declarations.
    """
    path = artifact_repo / "ai-skills.yaml"
    document = read_document(path)
    package = document["packages"][0]
    for role in ("integration", "lifecycle"):
        name = f"{role}.json"
        shutil.copyfile(src=FIXTURES / name, dst=artifact_repo / name)
        package["capabilities"].append({"id": role, "role": role, "path": name})
        package["include"].append(f"fixture/tools:{role}/{role}")
    path.write_text(dump_document(document))
    return artifact_repo


@pytest.mark.parametrize(
    ("argv", "pinned"), json.loads((FIXTURES / "launchers.json").read_bytes())
)
def test_launcher_pins(argv: list[str], pinned: bool) -> None:
    """A later pinned argument cannot mask a floating launcher."""
    assert_that(launchers([argv])[0]["pinned"]).is_equal_to(pinned)


@pytest.mark.parametrize("field", ["env", "headers"])
def test_bake_refuses_literal_secrets(
    executable_repo: Path, tmp_path: Path, field: str
) -> None:
    """No literal may reach either surface or appear in an error."""
    path = executable_repo / "integration.json"
    data = json.loads(path.read_bytes())
    data["mcpServers"]["local"][field] = {"EXAMPLE": "literal-value"}
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="references") as error:
        bake_fixture(root=executable_repo, destination=tmp_path / "output")
    assert_that(str(error.value)).does_not_contain("literal-value")


@pytest.mark.parametrize("forbid", [False, True])
def test_validate_launcher_severity(executable_repo: Path, forbid: bool) -> None:
    """Policy promotes warnings even without strict validation."""
    config = executable_repo / "integration.json"
    data = json.loads(config.read_bytes())
    for name in ("npx", "uvx", "pipx", "docker"):
        data["mcpServers"][name] = {"command": name, "args": ["run", "floating"]}
    config.write_text(json.dumps(data))
    path = executable_repo / "ai-skills.yaml"
    document = read_document(path)
    document["policy"]["trust"] = {"forbidUnpinnedLaunchers": forbid}
    path.write_text(dump_document(document))
    report = run(root=executable_repo, strict=False)
    findings = [
        item
        for item in report.stages["inventory"].findings
        if item.code == "unpinned-launcher"
    ]
    assert_that({item.message.split()[-1] for item in findings}).is_equal_to(
        {"npx", "bunx", "uvx", "pipx", "docker", "sh"}
    )
    assert_that({str(item.severity) for item in findings}).is_equal_to(
        {"error" if forbid else "warning"}
    )
    assert_that(report.ok).is_equal_to(not forbid)


def test_fetch_build_and_plan_without_processes(
    executable_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Fetch a synthetic archive and plan its actual tar with process APIs disabled."""

    def forbidden(*args: object, **kwargs: object) -> None:
        """Fail on any command invocation."""
        pytest.fail("unexpected subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    for name in dir(os):
        if name == "system" or name.startswith(
            ("exec", "spawn", "posix_spawn", "fork")
        ):
            monkeypatch.setattr(os, name, forbidden)
    for guard in (subprocess.run, os.system):
        assert_that(guard).is_same_as(forbidden)
        with pytest.raises(pytest.fail.Exception, match="unexpected subprocess"):
            guard("/process-guard")
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as archive:
        archive.add(executable_repo, arcname="archive")
    monkeypatch.setattr(
        vendor_plugins, "_http_get_bytes", lambda **kwargs: raw.getvalue()
    )
    vendor = Vendor(
        id="fixture",
        repo="fixture/artifacts",
        sha="a" * 40,
        skill_roots=(),
        license="MIT",
        homepage="",
    )
    root = tmp_path / "fetched"
    vendor_plugins._fetch_vendor_tree(vendor=vendor, dest=root)
    directory = tmp_path / "artifacts"
    bake_fixture(root=root, destination=directory)
    records = index_at(directory)["packages"][0]["capabilities"]
    assert_that(
        {item["role"]: item["execSurface"] for item in records if "execSurface" in item}
    ).is_equal_to(json.loads((FIXTURES / "golden.json").read_bytes()))
    profile = tmp_path / "selection.yaml"
    args = [
        "--artifacts",
        str(directory),
        "--repo-root",
        str(root),
        "--profile",
        str(profile),
    ]
    assert_that(cli.main(["plan", *args])).is_zero()
    assert_that(capsys.readouterr().out).contains(
        "policy-blocked: trust-missing", "surface delta", "grants:"
    )
    assert_that(cli.main(["install", "--dry-run", "--json", *args])).is_zero()
    result = json.loads(capsys.readouterr().out)
    assert_that(result["removed"][CAP]).contains("trust-missing")
    assert_that(result["kept"]["capabilities"]).does_not_contain(CAP)
    assert_that(profile.exists()).is_false()


@pytest.mark.parametrize("target", ["profile", "repo", "org"])
def test_confirm_list_and_revoke(
    executable_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    target: str,
) -> None:
    """An approval changes only the chosen policy and a revocation undoes it."""
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    profile = tmp_path / "profile.yaml"
    org = tmp_path / "org.yaml"
    org.write_text("apiVersion: ai-skills.dev/policy/v1\n")
    monkeypatch.setenv("AI_SKILLS_POLICY", str(org))
    args = ["--repo-root", str(executable_repo), "--profile", str(profile)]
    trust = ["trust", *args, "--target", target]
    grant = [*trust, "grant", CAP, "--artifacts", str(directory)]
    monkeypatch.setattr("builtins.input", lambda _: "no")
    assert_that(cli.main(grant)).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("commands", "TOKEN", "launchers")
    assert_that(profile.exists()).is_false()
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert_that(cli.main(grant)).is_zero()
    assert_that(load_profile(profile).policy is not None).is_equal_to(
        target == "profile"
    )
    capsys.readouterr()
    assert_that(cli.main([*trust, "list"])).is_zero()
    assert_that(capsys.readouterr().out).contains(CAP, "sha256:")
    plan = ["plan", *args, "--artifacts", str(directory)]
    assert_that(cli.main(plan)).is_zero()
    assert_that(capsys.readouterr().out).contains(f"{CAP}\tkeep")
    assert_that(cli.main([*trust, "revoke", CAP])).is_zero()
    assert_that(cli.main(plan)).is_zero()
    assert_that(capsys.readouterr().out).contains(
        f"{CAP}\tpolicy-blocked: trust-missing"
    )


def test_grant_eof_leaves_policy_unchanged(
    executable_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """EOF at confirmation is a quiet refusal, just like answering no."""
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    policy = tmp_path / "org.yaml"
    policy.write_text("apiVersion: ai-skills.dev/policy/v1\n")
    before = policy.read_bytes()
    monkeypatch.setenv("AI_SKILLS_POLICY", str(policy))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    args = [
        "trust",
        "grant",
        CAP,
        "--target",
        "org",
        "--repo-root",
        str(executable_repo),
        "--profile",
        str(tmp_path / "profile.yaml"),
        "--artifacts",
        str(directory),
    ]
    assert_that(cli.main(args)).is_equal_to(1)
    captured = capsys.readouterr()
    assert_that(captured.out).contains("Grant in")
    assert_that(captured.err).is_empty()
    assert_that(policy.read_bytes()).is_equal_to(before)


def test_unapproved_executables_never_reach_host(
    executable_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A real mixed-package install projects skills and excludes both executables."""
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    assert_that(
        cli.main(
            [
                "install",
                "--global",
                "--artifacts",
                str(directory),
                "-a",
                "cursor",
                "-y",
                "--json",
            ]
        )
    ).is_zero()
    removed = json.loads(capsys.readouterr().out)["removed"]
    assert_that(removed).is_equal_to(
        {
            CAP: "policy-blocked: trust-missing",
            "fixture/tools:lifecycle/lifecycle": "policy-blocked: trust-missing",
        }
    )
    assert_that((consumer / ".cursor/skills/start/SKILL.md").is_file()).is_true()
    for name in ("integration.json", "lifecycle.json"):
        assert_that(list(consumer.rglob(name))).is_empty()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"origin": "github.com/different/project"}, "trust-origin-changed"),
        ({"digest": "sha256:" + "0" * 64}, "trust-digest-changed"),
        ({"commands": [["bunx"]]}, "trust-new-surface"),
        ({"secrets": []}, "trust-new-surface"),
    ],
)
def test_verified_index_invalidation(
    executable_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, object],
    code: str,
) -> None:
    """The packaged install path checks grant scope again on the embedded index."""
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    records = index_at(directory)["packages"][0]["capabilities"]
    item = next(record for record in records if record["id"] == CAP)
    surface = dict(item["execSurface"])
    surface.pop("launchers")
    grant = {
        "capability": CAP,
        "origin": item["origin"],
        "digest": item["treeDigest"],
        **surface,
        **change,
    }
    (consumer / "ai-skills.yaml").write_text(
        dump_document({"policy": {"trust": {"grants": [grant]}}})
    )
    args = ["--artifacts", str(directory), "--repo-root", str(consumer)]
    assert_that(cli.main(["install", "--dry-run", "--json", *args])).is_zero()
    assert_that(json.loads(capsys.readouterr().out)["removed"][CAP]).is_equal_to(
        f"policy-blocked: {code}"
    )
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    assert_that(cli.main(["trust", "grant", CAP, "--target", "repo", *args])).is_zero()
    capsys.readouterr()
    assert_that(cli.main(["install", "--dry-run", "--json", *args])).is_zero()
    assert_that(json.loads(capsys.readouterr().out)["removed"]).does_not_contain(CAP)


def test_plan_reports_required_grant_before_closure_failure(
    executable_repo: Path,
    consumer: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing approval must be actionable even when a skill needs the server."""
    path = executable_repo / "ai-skills.yaml"
    document = read_document(path)
    document["packages"][0]["capabilities"][0]["requires"].append(CAP)
    path.write_text(dump_document(document))
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    args = ["--artifacts", str(directory), "--json", "--repo-root", str(consumer)]
    assert_that(cli.main(["plan", *args])).is_equal_to(1)
    captured = capsys.readouterr()
    report = {entry["id"]: entry for entry in json.loads(captured.out)}
    assert_that(report[CAP]["grant"]["capability"]).is_equal_to(CAP)
    assert_that(report[CAP]["delta"]["commands"]).is_not_empty()
    assert_that(report["fixture/tools:skill/start"]["state"]).is_equal_to(
        "policy-blocked"
    )
    assert_that(captured.err).contains("trust-missing")
    assert_that(cli.main(["install", *args])).is_equal_to(1)
    assert_that((consumer / ".config/ai-skills/selection.yaml").exists()).is_false()


@pytest.mark.parametrize(
    ("source", "restriction", "reason"),
    [
        ("org", {"trust": "forbid"}, "trust-forbidden"),
        ("org", {"trust": {"forbidUnpinnedLaunchers": True}}, "unpinned-launcher"),
        ("repo", {"trust": "forbid"}, "trust-forbidden"),
        ("repo", {"vendors": {"allow": []}}, "denied origin"),
        ("repo", {"vendors": {"deny": ["github.com/fixture/*"]}}, "denied origin"),
        ("profile", {"roles": {"allow": ["skill"]}}, "role integration"),
        ("profile", {"trust": "forbid"}, "trust-forbidden"),
        ("deny", {"deny": [{"origin": "github.com/fixture/*"}]}, "denied origin"),
    ],
)
@pytest.mark.parametrize("during", [False, True])
def test_grant_respects_effective_policy(
    executable_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    source: str,
    restriction: dict[str, object],
    reason: str,
    during: bool,
) -> None:
    """A veto in another source prevents the prompt or invalidates confirmation."""
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    profile = tmp_path / "profile.yaml"
    repo = tmp_path / "ai-skills.yaml"
    org = tmp_path / "org.yaml"
    version = {"apiVersion": "ai-skills.dev/policy/v1"}
    selection = {"apiVersion": "ai-skills.dev/selection/v1"}
    org.write_text(json.dumps(version))
    repo.write_text("{}")
    monkeypatch.setenv("AI_SKILLS_POLICY", str(org))

    def restrict() -> None:
        """Apply a veto outside the chosen grant destination."""
        if source == "org":
            org.write_text(json.dumps({**version, **restriction}))
        elif source == "repo":
            repo.write_text(json.dumps({"policy": restriction}))
        elif source == "profile":
            profile.write_text(
                json.dumps({**selection, "policy": {**version, **restriction}})
            )
        else:
            profile.write_text(json.dumps({**selection, **restriction}))

    def confirm(prompt: str) -> str:
        """Restrict the policy after review but before accepting."""
        assert_that(during).is_true()
        restrict()
        return "yes"

    if not during:
        restrict()
    monkeypatch.setattr("builtins.input", confirm)
    target = "profile" if source in {"org", "repo"} else "repo"
    args = [
        "trust",
        "grant",
        CAP,
        "--target",
        target,
        "--profile",
        str(profile),
        "--artifacts",
        str(directory),
        "--repo-root",
        str(tmp_path),
    ]
    assert_that(cli.main(args)).is_equal_to(1)
    captured = capsys.readouterr()
    assert_that(captured.err).contains("policy-blocked", reason)
    assert_that(bool(captured.out)).is_equal_to(during)
    if target == "repo":
        assert_that(repo.read_text()).is_equal_to("{}")
    else:
        assert_that(profile.exists()).is_false()


def test_grant_rejects_replaced_catalog(
    executable_repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A changed digest or command after the prompt requires fresh consent."""
    directory = tmp_path / "artifacts"
    bake_fixture(root=executable_repo, destination=directory)
    profile = tmp_path / "profile.yaml"

    def replace(prompt: str) -> str:
        """Replace the reviewed catalog before confirming."""
        path = executable_repo / "integration.json"
        data = json.loads(path.read_bytes())
        data["mcpServers"]["local"]["args"].append("different")
        path.write_text(json.dumps(data))
        directory.rename(tmp_path / "previous")
        bake_fixture(root=executable_repo, destination=directory)
        return "yes"

    monkeypatch.setattr("builtins.input", replace)
    args = [
        "trust",
        "grant",
        CAP,
        "--profile",
        str(profile),
        "--artifacts",
        str(directory),
        "--repo-root",
        str(executable_repo),
    ]
    assert_that(cli.main(args)).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("changed during confirmation")
    assert_that(profile.exists()).is_false()
