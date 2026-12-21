"""Caveman installs: cavecrew needs its specialists on every host it lands on.

A policy without specialists leaves cavecrew out. Without such a policy,
managed delivery projects the specialists where a host supports them and
omits them, with cavecrew, everywhere else.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from artifact_helpers import bake_fixture
from assertpy import assert_that
from install_helpers import profile_path, run

from ai_skills_engine import cli
from ai_skills_engine.manifest.edit import dump_document

pytest_plugins = ["install_helpers"]

_AGENTS = tuple(
    f"caveman/caveman:specialist/cavecrew-{name}"
    for name in ("builder", "investigator", "reviewer")
)
_POLICY_API = "apiVersion: ai-skills.dev/policy/v1\n"


def _cavecrew_artifact(
    *,
    source: Path,
    destination: Path,
    agents: bool = True,
    restriction: str = "",
    other: bool = False,
) -> Path:
    """Build a caveman-shaped artifact: cavecrew requires three agents.

    The package also has a plain ``caveman`` skill that needs nothing blocked.

    Args:
        source: Empty directory for the publication.
        destination: Artifact output directory.
        agents: Whether to publish the agents; without them, as before the
            crew arrived, cavecrew requires nothing.
        restriction: Extra frontmatter line for the reviewer agent.
        other: Also publish an unrelated ``tools`` package with one skill.

    Returns:
        Artifact directory.
    """
    for name in ("cavecrew", "caveman", *(("tools",) if other else ())):
        skill = source / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fixture.\n---\n\n# {name}\n"
        )
    (source / "agents").mkdir()
    capabilities: list[dict[str, object]] = [
        {"id": "cavecrew", "path": "skills/cavecrew"},
        {"id": "caveman", "path": "skills/caveman"},
    ]
    if agents:
        capabilities[0]["requires"] = list(_AGENTS)
    for agent in _AGENTS if agents else ():
        name = agent.rsplit("/", 1)[1]
        extra = restriction if name.endswith("reviewer") and restriction else ""
        (source / "agents" / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Crew agent.\nmodel: haiku\n"
            f"{extra}---\n\n# {name}\n"
        )
        capabilities.append(
            {"id": name, "path": f"agents/{name}.md", "role": "specialist"}
        )
    (source / "LICENSE").write_text("MIT License\n")
    document = {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": {"id": "caveman", "repo": "fixture/caveman"},
        "packages": [
            {"id": "caveman", "capabilities": capabilities},
            *(
                [
                    {
                        "id": "tools",
                        "capabilities": [{"id": "tools", "path": "skills/tools"}],
                    }
                ]
                if other
                else []
            ),
        ],
        "exports": ["caveman", *(["tools"] if other else [])],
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
        f"role specialist excluded by consumer policy.roles in {source} (allows: skill)"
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


_CREW = "caveman/caveman:skill/cavecrew"


def _managed(
    capsys: pytest.CaptureFixture[str],
    command: str,
    artifacts: Path,
    *hosts: str,
    bundle: str | None = None,
) -> dict[str, Any]:
    """Run a managed user install or update with no role policy.

    Args:
        capsys: Output capture.
        command: ``install`` or ``update``.
        artifacts: Artifact directory.
        *hosts: Agents to select.
        bundle: Optional bundle to select.

    Returns:
        The JSON report; the run must succeed.
    """
    agents = [flag for host in hosts for flag in ("-a", host)]
    if bundle:
        agents += ["--bundle", bundle]
    status, report, error = run(
        capsys, command, "--global", "--artifacts", str(artifacts), *agents, "-y"
    )
    assert_that(status).described_as(error).is_zero()
    return report or {}


def _crew_files(home: Path) -> list[str]:
    """List every delivered path naming the crew, relative to the home.

    Args:
        home: Injected home.

    Returns:
        Sorted relative paths.
    """
    return sorted(
        path.relative_to(home).as_posix()
        for path in home.rglob("*")
        if "cavecrew" in path.relative_to(home).as_posix() and path.is_file()
    )


def _unsupported(host: str) -> str:
    """Reason a host without a specialist target gives.

    Args:
        host: Managed host.

    Returns:
        Reason text.
    """
    return (
        f"unsupported projection: specialist on {host} "
        f"(managed user delivery has no specialist target for {host})"
    )


def _expected_omitted(host: str) -> dict[str, str]:
    """What a host without specialists omits: the agents and cavecrew.

    Args:
        host: Managed host.

    Returns:
        Omitted IDs with reasons.
    """
    reason = _unsupported(host)
    return {
        _CREW: f"requires {', '.join(_AGENTS)}; {reason}",
        **dict.fromkeys(_AGENTS, reason),
    }


@pytest.mark.parametrize("command", ["install", "update"])
def test_managed_default_policy_omits_crew_on_unsupported_host(
    tmp_path: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    """Codex has no specialist target: the rest installs, the crew is reported."""
    artifacts = _cavecrew_artifact(
        source=tmp_path / "src", destination=tmp_path / "out"
    )
    if command == "update":
        _managed(capsys, "install", artifacts, "codex")

    report = _managed(capsys, command, artifacts, "codex")

    assert_that(report["removed"]).is_empty()
    assert_that(report["omitted"]).is_equal_to({"codex": _expected_omitted("codex")})
    assert_that((consumer / ".codex/skills/caveman/SKILL.md").is_file()).is_true()
    assert_that(_crew_files(consumer)).is_empty()


@pytest.mark.parametrize("command", ["install", "update"])
def test_managed_default_policy_projects_crew_on_supported_host(
    tmp_path: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    """Cursor has a specialist target: cavecrew and its agents all land there."""
    artifacts = _cavecrew_artifact(
        source=tmp_path / "src", destination=tmp_path / "out"
    )
    if command == "update":
        _managed(capsys, "install", artifacts, "cursor")

    report = _managed(capsys, command, artifacts, "cursor")

    assert_that(report["omitted"]).is_empty()
    assert_that(_crew_files(consumer)).is_equal_to(
        [
            ".cursor/agents/cavecrew-builder.md",
            ".cursor/agents/cavecrew-investigator.md",
            ".cursor/agents/cavecrew-reviewer.md",
            ".cursor/skills/cavecrew/SKILL.md",
        ]
    )
    # cursor-agent carries name, description and body; the model is dropped.
    assert_that(
        (consumer / ".cursor/agents/cavecrew-builder.md").read_text()
    ).is_equal_to(
        "---\nname: cavecrew-builder\ndescription: Crew agent.\n---\n"
        "# cavecrew-builder\n"
    )


def test_managed_mixed_hosts_omit_only_where_unsupported(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """One run delivers the crew to Cursor and omits it on Codex; remove cleans up."""
    artifacts = _cavecrew_artifact(
        source=tmp_path / "src", destination=tmp_path / "out"
    )

    report = _managed(capsys, "install", artifacts, "codex", "cursor")

    assert_that(report["omitted"]).is_equal_to({"codex": _expected_omitted("codex")})
    assert_that(_crew_files(consumer)).contains(
        ".cursor/agents/cavecrew-reviewer.md", ".cursor/skills/cavecrew/SKILL.md"
    )
    assert_that([item for item in _crew_files(consumer) if "codex" in item]).is_empty()
    assert_that(
        cli.main(["remove", "--global", "-a", "cursor", "--vendor", "caveman"])
    ).is_zero()
    assert_that(_crew_files(consumer)).is_empty()
    assert_that((consumer / ".codex/skills/caveman/SKILL.md").is_file()).is_true()


def test_managed_update_retires_crew_that_now_needs_agents(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An existing install updates cleanly when cavecrew gains its agents."""
    before = _cavecrew_artifact(
        source=tmp_path / "v1", destination=tmp_path / "out1", agents=False
    )
    _managed(capsys, "install", before, "codex", "cursor")
    assert_that(_crew_files(consumer)).is_equal_to(
        [".codex/skills/cavecrew/SKILL.md", ".cursor/skills/cavecrew/SKILL.md"]
    )
    after = _cavecrew_artifact(source=tmp_path / "v2", destination=tmp_path / "out2")

    report = _managed(capsys, "update", after)

    assert_that(report["omitted"]).is_equal_to({"codex": _expected_omitted("codex")})
    assert_that([item for item in _crew_files(consumer) if "codex" in item]).is_empty()
    assert_that(_crew_files(consumer)).contains(".cursor/agents/cavecrew-builder.md")
    assert_that((consumer / ".codex/skills/caveman/SKILL.md").is_file()).is_true()


def test_managed_restricted_agent_omitted_where_restriction_is_lost(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """cursor-agent cannot carry tool restrictions, so it never widens one."""
    artifacts = _cavecrew_artifact(
        source=tmp_path / "src",
        destination=tmp_path / "out",
        restriction="tools: Read, Grep\n",
    )

    report = _managed(capsys, "install", artifacts, "cursor")

    reviewer = "caveman/caveman:specialist/cavecrew-reviewer"
    reason = (
        "unsupported projection: cursor-agent cannot carry tool restrictions (tools)"
    )
    assert_that(report["omitted"]).is_equal_to(
        {"cursor": {_CREW: f"requires {reviewer}; {reason}", reviewer: reason}}
    )
    assert_that(_crew_files(consumer)).is_equal_to(
        [
            ".cursor/agents/cavecrew-builder.md",
            ".cursor/agents/cavecrew-investigator.md",
        ]
    )


def test_managed_update_omits_nothing_on_a_host_without_caveman(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Caveman on Cursor and an unrelated bundle on Codex: Codex omits nothing."""
    artifacts = _cavecrew_artifact(
        source=tmp_path / "src", destination=tmp_path / "out", other=True
    )
    for bundle, host in (("caveman/caveman", "cursor"), ("caveman/tools", "codex")):
        _managed(capsys, "install", artifacts, host, bundle=bundle)

    report = _managed(capsys, "update", artifacts)

    assert_that(report["omitted"]).is_empty()
    assert_that((consumer / ".codex/skills/tools/SKILL.md").is_file()).is_true()
    assert_that([item for item in _crew_files(consumer) if "codex" in item]).is_empty()
    assert_that(_crew_files(consumer)).contains(".cursor/agents/cavecrew-builder.md")
