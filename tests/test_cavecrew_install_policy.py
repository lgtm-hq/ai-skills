"""Installing cavecrew under a policy without specialists fails and writes nothing."""

from __future__ import annotations

from pathlib import Path

import pytest
from artifact_helpers import bake_fixture
from assertpy import assert_that
from install_helpers import profile_path, run
from inventory_helpers import snapshot

from ai_skills_engine.manifest.edit import dump_document

pytest_plugins = ["install_helpers"]

_AGENTS = tuple(
    f"caveman/caveman:specialist/cavecrew-{name}"
    for name in ("builder", "investigator", "reviewer")
)
_POLICY_API = "apiVersion: ai-skills.dev/policy/v1\n"


def _cavecrew_artifact(*, source: Path, destination: Path) -> Path:
    """Build a caveman-shaped artifact: cavecrew requires three agents.

    Args:
        source: Empty directory for the publication.
        destination: Artifact output directory.

    Returns:
        Artifact directory.
    """
    skill = source / "skills" / "cavecrew"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: cavecrew\ndescription: Delegate to the crew.\n---\n\n# Crew\n"
    )
    (source / "agents").mkdir()
    capabilities: list[dict[str, object]] = [
        {"id": "cavecrew", "path": "skills/cavecrew", "requires": list(_AGENTS)}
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
def test_install_refuses_cavecrew_naming_agents_role_and_policy_source(
    tmp_path: Path,
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    layer: str,
) -> None:
    """The closure error names each agent, the role and the blocking source."""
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
    before = snapshot(consumer, work, artifacts)

    status, report, error = run(capsys, "install", "--artifacts", str(artifacts))

    assert_that(status).is_equal_to(1)
    assert_that(report).is_none()
    rule = (
        f"role specialist excluded by consumer policy.roles in {source} "
        "(allows: skill)"
    )
    for agent in _AGENTS:
        assert_that(error).contains(
            f"caveman/caveman:skill/cavecrew -> {agent} ({agent} policy-blocked: "
            + rule
        )
    if layer != "explicit":
        assert_that(error).does_not_contain(str(permissive))
    assert_that(snapshot(consumer, work, artifacts)).is_equal_to(before)
    assert_that(sorted(path.name for path in work.iterdir())).is_equal_to(
        ["ai-skills.yaml"] if layer == "repository" else []
    )
