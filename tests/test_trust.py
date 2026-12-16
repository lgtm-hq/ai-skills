"""Executable metadata, build diagnostics and the packaged sk consumer path."""

import io
import json
import shutil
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
    ("argv", "pinned"),
    [
        (["npx", "tool@latest", "other@2.3.4"], False),
        (["bunx", "@scope/pkg@^1.0.0"], False),
        (["npx", "-y", "@scope/pkg@1.2.3"], True),
        (["npx", "--package", "pkg@1.2.3", "tool"], True),
        (["npx", "-p", "pkg@1.2.3", "-p", "other", "tool"], False),
        (["env", "npx", "floating"], False),
        (["uvx", "--python", "3.12", "tool==1.2.3"], True),
        (["docker", "run", "--network", "host", "img@sha256:" + "f" * 64], True),
        (["uvx", "tool"], False),
        (["uvx", "tool@1.2.3"], True),
        (["pipx", "run", "tool"], False),
        (["pipx", "run", "--spec", "tool==2.1", "tool"], True),
        (["docker", "run", "server:latest", "x@sha256:" + "f" * 64], False),
        (["docker", "run", "-i", "--rm", "image@sha256:" + "a" * 64], True),
        (["/bin/sh", "-c", "npx pkg@1.2.3"], False),
    ],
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

    for name in (
        "subprocess.Popen",
        "subprocess.run",
        "os.system",
        "os.execv",
        "os.posix_spawn",
    ):
        monkeypatch.setattr(name, forbidden, raising=False)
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
