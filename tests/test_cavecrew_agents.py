"""Caveman's cavecrew agents ship as specialist capabilities (#741)."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from inventory_helpers import snapshot

from ai_skills_engine import cli
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.legacy import legacy_documents
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.registry.registry import load_registry

pytest_plugins = ["inventory_helpers"]

_ROOT = Path(__file__).resolve().parents[1]
_AGENTS = ("cavecrew-builder", "cavecrew-investigator", "cavecrew-reviewer")
_SPECIALISTS = tuple(f"caveman/caveman:specialist/{name}" for name in _AGENTS)


def _caveman_package(data: dict[str, Any]) -> dict[str, Any]:
    """Return the caveman mapped package from a manifest document.

    Args:
        data: Parsed ``ai-skills.yaml``.

    Returns:
        The mutable mapped package declaration.
    """
    vendor = next(item for item in data["vendors"] if item["id"] == "caveman")
    package: dict[str, Any] = vendor["mapping"]["packages"][0]
    return package


def _lock_capabilities() -> dict[str, dict[str, Any]]:
    """Index every capability recorded in the committed lock by ID.

    Returns:
        Capability records keyed by ID.
    """
    lock = json.loads((_ROOT / "ai-skills.lock").read_text(encoding="utf-8"))
    return {
        record["id"]: record
        for package in lock["packages"]
        for record in package.get("capabilities", ())
    }


def test_manifest_declares_agents_and_the_cavecrew_requirement() -> None:
    """The mapping declares the agents and cavecrew's hard edge to them."""
    package = _caveman_package(read_document(_ROOT / "ai-skills.yaml"))

    assert_that(package["agents"]).is_equal_to(list(_AGENTS))
    assert_that(package["capabilities"]["cavecrew"]["requires"]).is_equal_to(
        list(_SPECIALISTS)
    )


def test_lock_records_specialists_with_agent_lineage() -> None:
    """Each agent is a specialist whose upstream lineage is agents/<name>.md."""
    capabilities = _lock_capabilities()

    for name, identity in zip(_AGENTS, _SPECIALISTS, strict=True):
        upstream = capabilities[identity]["lineage"][0]["lineage"][0]
        assert_that(upstream["origin"]).is_equal_to("github.com/JuliusBrussee/caveman")
        assert_that(upstream["path"]).is_equal_to(f"agents/{name}.md")


def test_selecting_cavecrew_pulls_in_the_three_agents() -> None:
    """cavecrew's recorded closure contains every cavecrew agent."""
    closure = _lock_capabilities()["caveman/caveman:skill/cavecrew"]["closure"]

    assert_that(closure).contains(*_SPECIALISTS)


def test_legacy_registries_list_the_agents_on_the_caveman_plugin() -> None:
    """The derived vendors.yaml and npm data ship the agents in the plugin."""
    for path in (
        _ROOT / "vendors.yaml",
        _ROOT / "npm" / "ai-skills" / "data" / "vendors.yaml",
    ):
        vendor = next(
            item for item in load_registry(registry_path=path) if item.id == "caveman"
        )
        assert_that(vendor.plugins[0].agents).is_equal_to(_AGENTS)


def test_legacy_writer_accepts_requires_on_same_package_agents() -> None:
    """A legacy plugin always ships its agents, so this edge is representable."""
    data = read_document(_ROOT / "ai-skills.yaml")

    vendors = legacy_documents(data)["vendors.yaml"]["vendors"]

    caveman = next(item for item in vendors if item["id"] == "caveman")
    assert_that(caveman["plugins"][0]["agents"]).is_equal_to(list(_AGENTS))
    assert_that(caveman["plugins"][0]).does_not_contain_key("capabilities")


@pytest.mark.parametrize(
    ("target", "agents"),
    [
        pytest.param("caveman/caveman:skill/caveman", _AGENTS, id="skill"),
        pytest.param(
            "caveman/caveman:specialist/cavecrew-builder", (), id="undeclared-agent"
        ),
        pytest.param(
            "other/caveman:specialist/cavecrew-builder", _AGENTS, id="other-vendor"
        ),
    ],
)
def test_legacy_writer_still_rejects_other_requires(
    target: str, agents: tuple[str, ...]
) -> None:
    """Only requires on agents the same legacy plugin ships are allowed."""
    data = copy.deepcopy(read_document(_ROOT / "ai-skills.yaml"))
    package = _caveman_package(data)
    package["agents"] = list(agents)
    package["capabilities"]["cavecrew"]["requires"] = [target]

    assert_that(legacy_documents).raises(ValueError).when_called_with(data).contains(
        "cannot represent requires", "caveman/caveman:skill/cavecrew"
    )


def _crew_consumer(*, root: Path, vendor: Path) -> tuple[str, ...]:
    """Shape the inventory fixture like caveman: a skill requiring three agents.

    The consumer selects only that skill and its policy allows skills alone.

    Args:
        root: Consumer repository copied from the inventory fixture.
        vendor: Manifestless vendor snapshot copied from the fixture.

    Returns:
        The three blocked specialist IDs.
    """
    skill = vendor / "skills" / "crew"
    skill.mkdir()
    (skill / "SKILL.md").write_text(
        "---\nname: crew\ndescription: Delegates to the crew agents.\n---\n"
    )
    for name in _AGENTS:
        (vendor / "agents" / f"{name}.md").write_text(f"# {name}\n")
    agents = tuple(f"vendor/tools:specialist/{name}" for name in _AGENTS)
    document = read_document(root / "ai-skills.yaml")
    document["packages"][0]["include"] = []
    document["vendors"][0]["include"] = ["vendor/tools:skill/crew"]
    package = document["vendors"][0]["mapping"]["packages"][0]
    package["agents"] = [*package["agents"], *_AGENTS]
    package["capabilities"]["crew"] = {"requires": list(agents)}
    document["policy"] = {"roles": ["skill"]}
    (root / "ai-skills.yaml").write_text(dump_document(document))
    return agents


def test_policy_without_specialist_refuses_cavecrew_naming_agents_and_policy(
    inventory_repo: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Selecting the skill fails, names each agent and the rule, writes nothing."""
    root, vendor = inventory_repo
    agents = _crew_consumer(root=root, vendor=vendor)
    before = snapshot(root)
    args = ["--repo-root", str(root)]
    vendor_root = ["--vendor-root", f"vendor={vendor}"]

    assert_that(cli.main([*args, "plan", "--json", *vendor_root])).is_equal_to(1)

    output = json.loads(capsys.readouterr().out)
    findings = {
        item["location"]: item
        for item in output["diagnostics"]
        if item["code"] == "selection.required-unsupported"
    }
    assert_that(sorted(findings)).is_equal_to(sorted(agents))
    for agent in agents:
        assert_that(findings[agent]["message"]).contains(
            "vendor/tools:skill/crew requires",
            agent,
            "role specialist excluded by consumer policy.roles in ai-skills.yaml",
            "(allows: skill)",
        )
        assert_that(findings[agent]["chain"]).is_equal_to(
            ["vendor/tools:skill/crew", agent]
        )

    assert_that(cli.main([*args, "lock", *vendor_root])).is_not_zero()

    captured = capsys.readouterr()
    text = captured.out + captured.err
    assert_that(text).contains("selection.required-unsupported", *agents)
    assert_that(text).contains("policy.roles in ai-skills.yaml (allows: skill)")
    assert_that(snapshot(root)).is_equal_to(before)
    assert_that((root / "ai-skills.lock").exists()).is_false()
