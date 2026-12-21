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
from ai_skills_engine.inventory.load import load_inventory
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.identity import Role
from ai_skills_engine.manifest.legacy import legacy_documents
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.manifest.policy import Policy
from ai_skills_engine.registry.registry import load_registry
from ai_skills_engine.selection import select
from ai_skills_engine.selection.scope import SelectionScope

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


def _lock_capabilities(path: Path) -> dict[str, dict[str, Any]]:
    """Index every capability recorded in a lock by ID.

    Args:
        path: Lock file.

    Returns:
        Capability records keyed by ID.
    """
    lock = json.loads(path.read_text(encoding="utf-8"))
    return {
        record["id"]: record
        for package in lock["packages"]
        for record in package.get("capabilities", ())
    }


def _regenerate_caveman_lock(tmp_path: Path) -> Path:
    """Lock the real caveman mapping against a caveman-shaped vendor tree.

    The consumer copies caveman's entry from the catalog manifest, without
    its documentation resources, and the lock is built by the real CLI.

    Args:
        tmp_path: Private directory; the source cache is already isolated.

    Returns:
        The regenerated lock path.
    """
    vendor = tmp_path / "vendor"
    for name in ("cavecrew", "caveman"):
        (vendor / "skills" / name).mkdir(parents=True)
        (vendor / "skills" / name / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fixture.\n---\n\n# {name}\n"
        )
    (vendor / "agents").mkdir()
    for name in _AGENTS:
        (vendor / "agents" / f"{name}.md").write_text(
            f"---\nname: {name}\ndescription: Crew agent.\n---\n\n# {name}\n"
        )
    (vendor / "LICENSE").write_text("MIT License\n")
    entry = copy.deepcopy(
        next(
            item
            for item in read_document(_ROOT / "ai-skills.yaml")["vendors"]
            if item["id"] == "caveman"
        )
    )
    entry["mapping"]["packages"][0].pop("artifactResources")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "consumer", "repo": "fixture/consumer"},
                "vendors": [entry],
            }
        )
    )
    assert_that(
        cli.main(
            ["--repo-root", str(repo), "lock", "--vendor-root", f"caveman={vendor}"]
        )
    ).is_zero()
    return repo / "ai-skills.lock"


def test_manifest_declares_agents_and_the_cavecrew_requirement() -> None:
    """The mapping declares the agents and cavecrew's hard edge to them."""
    package = _caveman_package(read_document(_ROOT / "ai-skills.yaml"))

    assert_that(package["agents"]).is_equal_to(list(_AGENTS))
    assert_that(package["capabilities"]["cavecrew"]["requires"]).is_equal_to(
        list(_SPECIALISTS)
    )


def test_regenerated_lock_has_specialists_and_cavecrew_closure(
    tmp_path: Path,
) -> None:
    """A fresh lock of the caveman mapping matches the committed lock's shape."""
    fresh = _lock_capabilities(_regenerate_caveman_lock(tmp_path))
    committed = _lock_capabilities(_ROOT / "ai-skills.lock")

    for name, identity in zip(_AGENTS, _SPECIALISTS, strict=True):
        upstream = fresh[identity]["lineage"][0]["lineage"][0]
        assert_that(upstream["origin"]).is_equal_to("github.com/JuliusBrussee/caveman")
        assert_that(upstream["path"]).is_equal_to(f"agents/{name}.md")
        assert_that(
            committed[identity]["lineage"][0]["lineage"][0]["path"]
        ).is_equal_to(upstream["path"])
        assert_that(fresh[identity]["closure"]).is_equal_to([identity])
    cavecrew = "caveman/caveman:skill/cavecrew"
    assert_that(fresh[cavecrew]["closure"]).is_equal_to([cavecrew, *_SPECIALISTS])
    assert_that(committed[cavecrew]["closure"]).contains(*_SPECIALISTS)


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


def _crew_consumer(
    *,
    root: Path,
    vendor: Path,
    include: tuple[str, ...] | None = ("vendor/tools:skill/crew",),
) -> tuple[str, ...]:
    """Shape the inventory fixture like caveman: a skill requiring three agents.

    The consumer's policy allows skills alone. It includes the vendor with the
    given selectors, or takes the whole vendor by default when ``None``.

    Args:
        root: Consumer repository copied from the inventory fixture.
        vendor: Manifestless vendor snapshot copied from the fixture.
        include: Vendor include selectors, in the order written.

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
    if include is not None:
        document["vendors"][0]["include"] = list(include)
    package = document["vendors"][0]["mapping"]["packages"][0]
    package["agents"] = [*package["agents"], *_AGENTS]
    package["capabilities"]["crew"] = {"requires": list(agents)}
    document["policy"] = {"roles": ["skill"]}
    (root / "ai-skills.yaml").write_text(dump_document(document))
    return agents


_EXACT = "vendor/tools:skill/crew"


@pytest.mark.parametrize(
    "include",
    [
        pytest.param((_EXACT,), id="exact"),
        pytest.param(("vendor/tools", _EXACT), id="package-first"),
        pytest.param((_EXACT, "vendor/tools"), id="package-last"),
        pytest.param(("vendor/*", _EXACT), id="publisher-first"),
        pytest.param((_EXACT, "vendor/*"), id="publisher-last"),
        pytest.param(("vendor/tools:skill/c*", _EXACT), id="glob-first"),
        pytest.param((_EXACT, "vendor/tools:skill/c*"), id="glob-last"),
    ],
)
def test_policy_without_specialist_refuses_cavecrew_naming_agents_and_policy(
    inventory_repo: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
    include: tuple[str, ...],
) -> None:
    """An exact include fails, names each agent and the rule, writes nothing.

    A broader selector beside the exact ID never downgrades it to the default
    warning, in any order.
    """
    root, vendor = inventory_repo
    agents = _crew_consumer(root=root, vendor=vendor, include=include)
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


def test_default_selection_leaves_cavecrew_out_and_plans_the_rest(
    inventory_repo: tuple[Path, Path],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A skill-only consumer taking the vendor by default still gets its skills."""
    root, vendor = inventory_repo
    agents = _crew_consumer(root=root, vendor=vendor, include=None)
    before = snapshot(root)

    status = cli.main(
        [
            "--repo-root",
            str(root),
            "plan",
            "--json",
            "--vendor-root",
            f"vendor={vendor}",
        ]
    )

    output = json.loads(capsys.readouterr().out)
    assert_that(status).is_zero()
    states = {item["id"]: item for item in output["capabilities"]}
    crew = states["vendor/tools:skill/crew"]
    assert_that(crew["state"]).is_equal_to("unsupported")
    assert_that(crew["reason"]).contains(
        *agents, "role specialist excluded by consumer policy.roles in ai-skills.yaml"
    )
    assert_that(states["vendor/tools:skill/helper"]["state"]).is_equal_to("selected")
    codes = [item["code"] for item in output["diagnostics"]]
    assert_that(codes).does_not_contain("selection.required-unsupported")
    warning = next(
        item
        for item in output["diagnostics"]
        if item["code"] == "selection.default-requires-blocked-role"
    )
    assert_that(warning["warning"]).is_true()
    assert_that(warning["location"]).is_equal_to("vendor/tools:skill/crew")
    assert_that(warning["message"]).contains(
        "left out of default include vendor:vendor",
        *agents,
        "policy.roles in ai-skills.yaml (allows: skill)",
    )
    assert_that(snapshot(root)).is_equal_to(before)


@pytest.mark.parametrize(
    ("default_scope", "exact_scope"),
    [
        pytest.param("vendor:a", "vendor:z", id="default-sorts-first"),
        pytest.param("vendor:z", "vendor:a", id="exact-sorts-first"),
    ],
)
def test_exact_include_in_another_scope_beats_a_default_include(
    inventory_repo: tuple[Path, Path],
    default_scope: str,
    exact_scope: str,
) -> None:
    """A vendor default include never hides an exact include elsewhere."""
    root, vendor = inventory_repo
    agents = _crew_consumer(root=root, vendor=vendor, include=None)
    inventory = load_inventory(
        root, vendor_roots={"vendor": vendor}, selection_candidates=True
    )
    identities = [
        *(str(item.id) for item in inventory.capabilities),
        *(str(item.id) for item in inventory.resources),
    ]
    members = tuple(sorted(key for key in identities if key.startswith("vendor/")))

    result = select(
        inventory,
        scopes=(
            SelectionScope(location=default_scope, members=members),
            SelectionScope(location=exact_scope, members=members, include=(_EXACT,)),
        ),
        policy=Policy(roles=(Role.SKILL,)),
        policy_source="ai-skills.yaml",
    )

    codes = {item.code: item for item in result.diagnostics}
    assert_that(codes).does_not_contain_key("selection.default-requires-blocked-role")
    blocked = sorted(
        item.location
        for item in result.diagnostics
        if item.code == "selection.required-unsupported"
    )
    assert_that(blocked).is_equal_to(sorted(agents))
    crew = next(item for item in result.capabilities if item.id == _EXACT)
    assert_that(crew.reason).is_equal_to(f"include: {_EXACT}")
