"""Policy is consumer-owned and is enforced before any artifact or profile write."""

from pathlib import Path

import pytest
import yaml
from assertpy import assert_that
from install_helpers import GOLDEN, X_ORIGIN, build_two_hop, profile_path, run

from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.policy import load_policy
from ai_skills_engine.install.profile import load_profile
from ai_skills_engine.manifest.codec import encode
from ai_skills_engine.manifest.load import load_manifest

pytest_plugins = ["install_helpers"]
API = "apiVersion: ai-skills.dev/policy/v1\n"


def test_merge_all_sources(tmp_path: Path) -> None:
    """A later source cannot clear earlier restrictions even with empty lists."""
    system = tmp_path / "system"
    explicit = tmp_path / "explicit"
    system.write_text(
        API + "transports: {allow: [npm, file]}\n"
        "roles: {allow: [skill, specialist]}\n"
        "hosts: {cursor: {modes: [repo-materialize]}}\n"
        "vendors: {deny: [x], allow: [a, b]}\nprovenance: {strict: true}\n"
    )
    explicit.write_text(
        API + "transports: {allow: [file, git]}\n"
        "roles: {allow: [skill, workflow]}\n"
        "vendors: {deny: [y], allow: [b, c]}\nprovenance: {strict: false}\n"
    )
    repo = tmp_path / "ai-skills.yaml"
    repo.write_text(
        "apiVersion: ai-skills.dev/v1\npublisher: {id: test}\npolicy:\n"
        "  hosts: {cursor: {modes: [native-plugin, repo-materialize]}}\n"
        "  roles: {allow: [skill, instruction]}\n"
        "  vendors: {deny: [z]}\n  provenance: {mode: strict, strict: false}\n"
        "  transports: {allow: [file]}\n  repoMaterialize: committed\n"
    )
    model = load_manifest(repo)
    encoded = encode(model)["policy"]
    for key, value in yaml.safe_load(repo.read_text())["policy"].items():
        if key == "provenance":
            assert_that(encoded[key]["strict"]).is_false()
            assert_that(encoded[key]["mode"]).is_equal_to("strict")
        else:
            assert_that(encoded[key]).is_equal_to(value)
    profile = tmp_path / "selection.yaml"
    profile.write_text(
        "apiVersion: ai-skills.dev/selection/v1\npolicy:\n"
        "  apiVersion: ai-skills.dev/policy/v1\n  vendors: {deny: [w]}\n"
    )
    policy = load_policy(
        system=system,
        env={"AI_SKILLS_POLICY": str(explicit)},
        repo_root=tmp_path,
        profile_path=profile,
        profile=load_profile(profile).policy,
    )
    assert_that(policy.strict).is_true()
    assert_that(policy.roles).is_equal_to({"skill"})
    assert_that([rule.origin for rule in policy.denies]).contains_only(
        "x", "y", "z", "w"
    )
    policy.require_transport("file")
    for kind in ("git", "npm", "release-asset", "other"):
        with pytest.raises(InstallError, match="transport"):
            policy.require_transport(kind)
    policy.require_modes("cursor", {"repo-materialize"})
    with pytest.raises(InstallError, match="system"):
        policy.require_modes("cursor", {"native-plugin"})


@pytest.mark.parametrize(
    "policy",
    [
        "apiVersion: unknown",
        API + "trust: {}",
        API + "hosts: {cursor: {mode: [native-plugin]}}",
        API + "vendors: {deny: [null]}",
        API + "transports: {allow: [https]}",
        API + "roles: {allow: [skill]}\nroles: {allow: []}",
        API + "provenance: {strict: 'false'}",
        API + "transports: {allow: []}",
        None,
    ],
)
def test_policy_refusal_precedes_artifact_read(
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    policy: str | None,
) -> None:
    """Even a nonexistent artifact cannot mask a bad or restrictive policy."""
    path = consumer / "org.yaml"
    if policy is not None:
        path.write_text(policy)
    monkeypatch.setenv("AI_SKILLS_POLICY", str(path))
    status, _, error = run(capsys, "install", "--artifacts", "never-open")
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("org.yaml").does_not_contain("never-open")
    assert_that(profile_path(consumer).exists()).is_false()


@pytest.mark.parametrize(
    "flag", [("--mode", "native-plugin"), ("--projector", "native")]
)
def test_mode_over_policy_fails_before_read(
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    flag: tuple[str, str],
) -> None:
    """Both the new flag and its deprecated spelling are authority-limited."""
    Path("ai-skills.yaml").write_text(
        "policy: {hosts: {cursor: {modes: [repo-materialize]}}}"
    )
    status, _, error = run(
        capsys, "install", "--artifacts", "never-open", "-a", "cursor", *flag
    )
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("policy-blocked", "ai-skills.yaml").does_not_contain(
        "never-open"
    )
    assert_that(profile_path(consumer).exists()).is_false()


@pytest.mark.parametrize(
    "vendor",
    [f"deny: [{X_ORIGIN}]", "allow: [github.com/fixture/y, github.com/fixture/z]"],
)
def test_policy_follows_two_reexports_and_resource_copies(
    tmp_path: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    vendor: str,
) -> None:
    """Re-exporting a denied capability or shared resource cannot clear its origin."""
    artifacts = build_two_hop(tmp_path / "src", tmp_path / "out")
    Path("ai-skills.yaml").write_text(f"policy:\n  vendors: {{{vendor}}}\n")
    args = ("install", "--artifacts", str(artifacts))
    status, _, error = run(capsys, *args)
    assert_that(status).is_equal_to(1)
    assert_that(error).contains(
        "z/tools:skill/helper -> x/tools:resource/script", "ai-skills.yaml"
    )
    excludes = [
        f"--exclude=capability:z/tools:skill/{n}" for n in ("first", "helper", "second")
    ]
    status, report, _ = run(capsys, *args, *excludes)
    assert_that(status).is_zero()
    assert_that(report["kept"] if report else None).is_equal_to(
        {"capabilities": ["z/tools:skill/own"], "resources": []}
    )
    assert_that(load_profile(profile_path(consumer)).deny).is_empty()


def test_profile_role_filter_survives_write_and_update(
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The profile writer preserves policy, and blocked roles leave no resources."""
    path = profile_path(consumer)
    path.parent.mkdir(parents=True)
    path.write_text(
        "apiVersion: ai-skills.dev/selection/v1\npolicy:\n"
        "  apiVersion: ai-skills.dev/policy/v1\n  roles: {allow: []}\n"
    )
    original = load_profile(path).policy
    for command in ("install", "update"):
        status, report, _ = run(capsys, command, "--artifacts", str(GOLDEN))
        assert_that(status).is_zero()
        assert_that(report["kept"] if report else None).is_equal_to(
            {"capabilities": [], "resources": []}
        )
        assert_that(load_profile(path).policy).is_equal_to(original)


def test_attestation_rules_intersect_and_round_trip(tmp_path: Path) -> None:
    """A later empty identity list denies all and cannot clear required."""
    system = tmp_path / "system"
    identity = {
        "origin": X_ORIGIN,
        "issuer": "https://token.actions.githubusercontent.com",
        "san": "https://github.com/fixture/x/.github/workflows/build.yml@refs/tags/v*",
        "trustedRoot": "/etc/ai-skills/private.json",
    }
    source = {"required": True, "identities": [identity]}
    system.write_text(API + yaml.safe_dump({"attestation": source}))
    repo = tmp_path / "ai-skills.yaml"
    repo.write_text(
        "apiVersion: ai-skills.dev/v1\npublisher: {id: test}\n"
        "policy:\n  attestation: {required: false, identities: []}\n"
    )
    policy = load_policy(
        system=system,
        env={},
        repo_root=tmp_path,
        profile_path=tmp_path / "profile",
        profile=None,
    )
    assert_that(policy.attestation_required).is_true()
    assert_that(policy.attestation_rules).is_equal_to(
        [{"identities": [identity]}, {"identities": []}]
    )
    assert_that(encode(load_manifest(repo))["policy"]["attestation"]).is_equal_to(
        {"required": False, "identities": []}
    )


@pytest.mark.parametrize(
    "rule",
    [
        "required: 'false'",
        "required: true, extra: true",
        "identities: [{origin: x}]",
        "trustedRoot: relative.json",
        (
            "identities: [{origin: github.com/x/y, issuer: https://issuer, "
            "san: https://example/v*, extra: bad}]"
        ),
    ],
)
def test_invalid_attestation_policy_before_read(
    consumer: Path, capsys: pytest.CaptureFixture[str], rule: str
) -> None:
    """Do not silently discard unknown attestation or identity fields."""
    Path("ai-skills.yaml").write_text(f"policy:\n  attestation: {{{rule}}}\n")
    status, _, error = run(capsys, "install", "--artifacts", "never-open")
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("invalid policy").does_not_contain("never-open")
    assert_that(profile_path(consumer).exists()).is_false()


def test_required_attestation_precedes_writes(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A missing mandatory bundle blocks profile and receipt creation."""
    Path("ai-skills.yaml").write_text("policy: {attestation: {required: true}}")
    status, _, error = run(capsys, "install", "--artifacts", str(golden))
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("missing bundle", "fixture--tools.tar.sigstore.json")
    assert_that(list(consumer.iterdir())).is_empty()
