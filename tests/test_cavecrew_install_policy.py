"""Installing caveman under a policy without specialists leaves cavecrew out."""

from __future__ import annotations

from pathlib import Path

import pytest
from artifact_helpers import bake_fixture
from assertpy import assert_that
from install_helpers import profile_path, run

from ai_skills_engine.manifest.edit import dump_document

pytest_plugins = ["install_helpers"]

_AGENTS = tuple(
    f"caveman/caveman:specialist/cavecrew-{name}"
    for name in ("builder", "investigator", "reviewer")
)
_POLICY_API = "apiVersion: ai-skills.dev/policy/v1\n"


def _cavecrew_artifact(*, source: Path, destination: Path) -> Path:
    """Build a caveman-shaped artifact: cavecrew requires three agents.

    The package also has a plain ``caveman`` skill that needs nothing blocked.

    Args:
        source: Empty directory for the publication.
        destination: Artifact output directory.

    Returns:
        Artifact directory.
    """
    for name in ("cavecrew", "caveman"):
        skill = source / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fixture.\n---\n\n# {name}\n"
        )
    (source / "agents").mkdir()
    capabilities: list[dict[str, object]] = [
        {"id": "cavecrew", "path": "skills/cavecrew", "requires": list(_AGENTS)},
        {"id": "caveman", "path": "skills/caveman"},
    ]
    for agent in _AGENTS:
        name = agent.rsplit("/", 1)[1]
        (source / "agents" / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Crew agent.\n---\n\n# {name}\n"
        )
        capabilities.append(
            {"id": name, "path": f"agents/{name}.md", "role": "specialist"}
        )
    (source / "LICENSE").write_text("MIT License\n")
    document = {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": {"id": "caveman", "repo": "fixture/caveman"},
        "packages": [{"id": "caveman", "capabilities": capabilities}],
        "exports": ["caveman"],
    }
    (source / "ai-skills.yaml").write_text(dump_document(document))
    bake_fixture(root=source, destination=destination)
    return destination


@pytest.mark.parametrize("layer", ["repository", "explicit", "profile"])
def test_install_leaves_cavecrew_out_naming_agents_role_and_policy_source(
    tmp_path: Path,
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    layer: str,
) -> None:
    """Install keeps the rest, reports cavecrew with the blocking rule only."""
    artifacts = _cavecrew_artifact(
        source=tmp_path / "src", destination=tmp_path / "out"
    )
    work = Path.cwd()
    # A permissive layer is never named; only the rule that blocks is.
    permissive = tmp_path / "org.yaml"
    permissive.write_text(_POLICY_API + "roles: {allow: [skill, specialist]}\n")
    monkeypatch.setenv("AI_SKILLS_POLICY", str(permissive))
    if layer == "repository":
        source = work / "ai-skills.yaml"
        source.write_text("policy:\n  roles: {allow: [skill]}\n")
    elif layer == "explicit":
        source = permissive
        source.write_text(_POLICY_API + "roles: {allow: [skill]}\n")
    else:
        source = profile_path(consumer)
        source.parent.mkdir(parents=True)
        source.write_text(
            "apiVersion: ai-skills.dev/selection/v1\npolicy:\n"
            "  apiVersion: ai-skills.dev/policy/v1\n  roles: {allow: [skill]}\n"
        )

    status, report, error = run(capsys, "install", "--artifacts", str(artifacts))

    assert_that(status).described_as(error).is_zero()
    assert_that(report).is_not_none()
    report = report or {}
    assert_that(report["kept"]["capabilities"]).is_equal_to(
        ["caveman/caveman:skill/caveman"]
    )
    rule = (
        f"role specialist excluded by consumer policy.roles in {source} "
        "(allows: skill)"
    )
    removed = report["removed"]
    assert_that(removed["caveman/caveman:skill/cavecrew"]).is_equal_to(
        f"policy-blocked: requires {', '.join(_AGENTS)}; {rule}"
    )
    for agent in _AGENTS:
        assert_that(removed[agent]).is_equal_to(f"policy-blocked: {rule}")
    if layer != "explicit":
        assert_that(str(report)).does_not_contain(str(permissive))
    written = [
        path
        for home in (consumer, work)
        for path in home.rglob("*")
        if "cavecrew" in path.relative_to(home).as_posix()
    ]
    assert_that(written).is_empty()
