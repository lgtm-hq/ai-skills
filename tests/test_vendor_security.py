"""Security exclusions across inventory, lock, repin and compatibility copies."""

import json
import shutil
import tarfile
from dataclasses import replace
from pathlib import Path

import pytest
from assertpy import assert_that
from provenance_helpers import vendor_roots
from repin_helpers import load_case
from test_bake_vendor_plugins import _write_registry
from test_generate_readme import _write_fake_repo
from test_vendor_exclusions import PIN, REPIN, _consumer, _errors, _skill

from ai_skills_engine import artifact, cli
from ai_skills_engine.artifacts.drift import manifest_digest
from ai_skills_engine.artifacts.legal import legal_files
from ai_skills_engine.artifacts.snapshot import publications
from ai_skills_engine.artifacts.upstream_links import Upstream, rewrite_upstream_links
from ai_skills_engine.bake import vendor_plugins
from ai_skills_engine.generate import readme
from ai_skills_engine.inventory import load_inventory
from ai_skills_engine.lockfile import read_lock
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.legacy import legacy_documents
from ai_skills_engine.manifest.load import load_manifest, read_document
from ai_skills_engine.provenance.hop import LineageHop
from ai_skills_engine.provenance.model import Lineage
from ai_skills_engine.registry.exclusions import parse_exclusions
from ai_skills_engine.registry.plugin_bake import bake_vendor_plugins as bake_slices
from ai_skills_engine.registry.registry import load_registry
from ai_skills_engine.registry.security import filtered_plugin
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.registry.vendor_plugin import VendorPlugin
from ai_skills_engine.repin.compare import compare
from ai_skills_engine.repin.render import render_markdown

UNSAFE = {
    "path": "scripts/s.py",
    "reason": "Unsafe overwrite.",
    "category": "security",
    "cause": "accidental",
}
RETIRED = {
    "id": "vendor",
    "repo": "upstream/skills",
    "date": "2026-12-21",
    "sha": PIN,
    "cause": "compromised",
    "reason": "Publisher reported a compromise.",
}


def _tree(root: Path, *names: str) -> Path:
    """Create one file per skill and a standalone script.

    Args:
        root: Pinned tree.
        names: Skill names.

    Returns:
        Vendor root.
    """
    for name in names:
        _skill(root / "skills" / name, name)
    (root / "scripts").mkdir()
    (root / "scripts/s.py").write_text("print('unsafe fixture')\n")
    return root


def _append(root: Path, name: str, body: str) -> None:
    """Add a caller or documentation link to a skill.

    Args:
        root: Pinned tree.
        name: Skill id.
        body: Additional content.
    """
    with (root / "skills" / name / "SKILL.md").open("a") as stream:
        stream.write(body + "\n")


def test_security_closure_in_both_planes_and_reports(tmp_path: Path) -> None:
    """Two script callers and an indirect caller make exactly half the pin."""
    tree = _tree(tmp_path / "source", "a", "b", "c", "keep", "x", "y", "z")
    _append(tree, "a", "Run python ../../scripts/s.py")
    _append(tree, "b", "python3 scripts/s.py")
    _append(tree, "c", "Invoke skill a.")
    _append(tree, "keep", "[scripts](/scripts)")
    root = _consumer(
        tmp_path / "consumer",
        [UNSAFE],
        extraFiles=["scripts/s.py"],
        description="Tools",
    )
    manifest = root / "ai-skills.yaml"
    data = read_document(manifest)
    data["vendors"][0]["homepage"] = "https://github.com/upstream/skills"
    manifest.write_text(dump_document(data))
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that(
        [item.message for item in result.diagnostics if not item.warning]
    ).is_empty()
    excluded = ["scripts/s.py", "skills/a", "skills/b", "skills/c"]
    assert_that([row.path for row in result.excluded]).is_equal_to(excluded)
    assert_that({row.category for row in result.excluded}).is_equal_to({"security"})
    assert_that({row.cause for row in result.excluded}).is_equal_to({"accidental"})
    assert_that({row.reason for row in result.excluded}).is_equal_to({UNSAFE["reason"]})
    assert_that([cap.id.name for cap in result.capabilities]).is_equal_to(
        ["keep", "x", "y", "z"]
    )
    assert_that(result.resources).is_empty()
    report = render_markdown(
        compare(**load_case(REPIN / "updated.input.json"), excluded=result.excluded)
    )
    assert_that(report).contains(
        *excluded, "accidental", "security excluded", UNSAFE["reason"]
    )
    args = ["--repo-root", str(root)]
    assert_that(cli.main([*args, "lock", "--vendor-root", f"vendor={tree}"])).is_zero()
    assert_that(cli.main([*args, "lock", "--check"])).is_zero()
    assert_that(cli.main([*args, "build"])).is_zero()
    for name, document in legacy_documents(data).items():
        (root / name).write_text(dump_document(document))
    vendor_plugins.bake(repo_root=root, vendor_trees={"vendor": tree})
    baked = root / "plugins-baked"
    assert_that(vendor_plugins.check(repo_root=root)).is_zero()
    assert_that((baked / "COVERAGE.md").read_text()).contains(
        *excluded, "accidental", "SECURITY EXCLUDED", UNSAFE["reason"]
    )
    assert_that((baked / "skills/s.py").exists()).is_false()
    assert_that(
        sorted(path.name for path in (baked / "skills/skills").iterdir())
    ).is_equal_to(["keep", "x", "y", "z"])
    copies = list(root.rglob("keep/SKILL.md"))
    assert_that(copies).contains(baked / "skills/skills/keep/SKILL.md")
    for file in copies:
        assert_that(file.read_text()).contains("[scripts](/scripts)").does_not_contain(
            "https://"
        )
    assert_that((baked / "BAKE.json").read_text()).contains("security-excluded")


@pytest.mark.parametrize(
    ("skills", "extra", "expected"),
    [
        (3, 0, "2/3 items"),
        (4, 1, "3/5 files"),
        (4, 0, ""),
        (5, 0, ""),
    ],
)
def test_union_limits_are_independent(
    tmp_path: Path, skills: int, extra: int, expected: str
) -> None:
    """Two overlapping rules share a denominator across multiple slices."""
    tree = _tree(tmp_path / "source", *list("abcde"[:skills]))
    _append(tree, "b", "Call a.")
    if extra:
        (tree / "skills/a/extra.txt").write_text("data")
    elif skills == 3:
        (tree / "skills/c/one.txt").write_text("data")
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="skills/a"), dict(UNSAFE, path="skills/b")],
    )
    data = read_document(root / "ai-skills.yaml")
    packages = data["vendors"][0]["mapping"]["packages"]
    packages.append({"id": "again", "skillsRoot": "skills", "skills": ["c"]})
    (root / "ai-skills.yaml").write_text(dump_document(data))
    errors = _errors(root, tree)
    if expected:
        assert_that(errors).contains("Retire vendor", "exceeds 50%", expected)
    else:
        assert_that(errors).is_empty()
        result = load_inventory(root, vendor_roots={"vendor": tree})
        assert_that([item.path for item in result.excluded]).is_equal_to(
            ["skills/a", "skills/b", "skills/b"]
        )


def test_agent_cycle_and_nested_unsafe_file(tmp_path: Path) -> None:
    """An agent, two skills in a cycle and the unsafe file's owner drop once."""
    tree = _tree(tmp_path / "source", "a", "b", "keep", "x", "y", "z")
    (tree / "agents").mkdir()
    (tree / "agents/review.md").write_text("Call skill b.")
    (tree / "skills/a/bad.sh").write_text("exit 1")
    _append(tree, "b", "/a")
    _append(tree, "a", "skill:b")
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path="skills/a/bad.sh")], agents=["review"]
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["agents/review.md", "skills/a", "skills/b"]
    )
    assert_that(
        [item.message for item in result.diagnostics if not item.warning]
    ).is_empty()


def test_no_dependents_and_preference_rule(tmp_path: Path) -> None:
    """Security can name a nested file while preference cannot."""
    tree = _tree(tmp_path / "source", "a", "b", "c")
    (tree / "skills/a/bad.sh").write_text("exit 1")
    rule = dict(UNSAFE, path="skills/a/bad.sh")
    root = _consumer(tmp_path / "consumer", [rule])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(["skills/a"])
    del rule["category"], rule["cause"]
    _consumer(root, [rule])
    assert_that(_errors(root, tree)).contains("exclude the whole skill")


@pytest.mark.parametrize(
    "body",
    [
        "python scripts/${name}.py",
        "Call missing.",
        "Invoke the chosen skill.",
        "opaque dependency",
        "python scripts/missing.py",
        "Run $SCRIPT",
    ],
)
def test_unindexed_text_is_not_a_vendor_call(tmp_path: Path, body: str) -> None:
    """Only references to indexed vendor items affect security filtering."""
    tree = _tree(tmp_path / "source", "a", "b")
    _append(tree, "b", body)
    root = _consumer(tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]])
    assert_that(_errors(root, tree)).is_empty()


def test_declared_edges_and_broken_selectors(tmp_path: Path) -> None:
    """Declared resources and requires contribute to closure even without prose."""
    tree = _tree(tmp_path / "source", "a", "b", "x", "y", "z")
    edges = {
        "a": {"resources": ["vendor/skills:resource/s"]},
        "b": {"requires": ["vendor/skills:skill/a"]},
    }
    root = _consumer(
        tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]], capabilities=edges
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["scripts/s.py", "skills/a", "skills/b"]
    )
    edges["a"]["resources"] = ["vendor/skills:resource/missing"]
    _consumer(root, [UNSAFE], extraFiles=[UNSAFE["path"]], capabilities=edges)
    assert_that(_errors(root, tree)).contains("Unresolved security dependency")


def test_normalized_and_moved_links_never_go_live(tmp_path: Path) -> None:
    """Protection precedes relocation, digesting and moved-target resolution."""
    tree = _tree(tmp_path / "source", "a", "b")
    upstream = Upstream(
        root=tree,
        origin="github.com/upstream/skills",
        sha=PIN,
        blocked=("skills/a",),
        moved=lambda _: "skills/a/SKILL.md",
    )
    text = '[old](/old) ![raw](../%61/SKILL.md?q#part) <a href="/skills/a/">doc</a>'
    rendered, records = rewrite_upstream_links(
        text=text,
        source_file=tree / "skills/b/SKILL.md",
        upstream=upstream,
        inside=lambda _: None,
    )
    assert_that(rendered).is_equal_to(text)
    assert_that(records).is_length(3)
    assert_that({record.reason for record in records}).is_equal_to(
        {"security-excluded"}
    )


def test_compromise_forbids_an_active_vendor_even_below_threshold(
    tmp_path: Path,
) -> None:
    """One of ten items would qualify for partial removal only for an accident."""
    tree = _tree(tmp_path / "source", *list("abcdefghij"))
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/a")])
    assert_that(_errors(root, tree)).is_empty()
    manifest = root / "ai-skills.yaml"
    data = read_document(manifest)
    data["retiredVendors"] = [RETIRED]
    manifest.write_text(dump_document(data))
    with pytest.raises(ValueError, match="Retired vendor"):
        load_inventory(root, vendor_roots={"vendor": tree})
    del data["vendors"], data["exports"]
    manifest.write_text(dump_document(data))
    assert_that(load_inventory(root).capabilities).is_empty()
    assert_that(legacy_documents(data)["vendors.yaml"]["vendors"]).is_empty()


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("date", "2026-02-31"),
        ("sha", "bad"),
        ("reason", "two\nlines"),
        ("reason", " "),
        ("cause", "preference"),
        ("unknown", "bad"),
    ],
)
def test_strict_retirement_records(tmp_path: Path, key: str, value: str) -> None:
    """The public list accepts only complete, unambiguous records."""
    path = tmp_path / "ai-skills.yaml"
    path.write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "demo"},
                "retiredVendors": [{**RETIRED, key: value}],
            }
        )
    )
    with pytest.raises(ValueError, match="schema"):
        load_manifest(path)


def test_offline_artifacts_reject_retired_reexport(
    provenance_repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Z's retirement must block X through Y even without a provenance deny rule."""
    root = provenance_repo / "z"
    path = root / "ai-skills.yaml"
    data = read_document(path)
    del data["policy"]
    data["retiredVendors"] = [dict(RETIRED, repo="Fixture/X")]
    path.write_text(dump_document(data))
    args = ["--repo-root", str(root), "bake", "artifacts"]
    for alias, tree in vendor_roots(provenance_repo).items():
        args.extend(["--vendor-root", f"{alias}={tree}"])
    result = cli.main(args)
    assert_that((root / "dist/artifacts/x--tools.tar").exists()).is_false()
    assert_that(result).is_not_zero()
    assert_that(capsys.readouterr().err).contains("Vendor policy", "fixture/x")
    with pytest.raises(ValueError, match="retired fixture/x"):
        load_inventory(
            root, vendor_roots={"y": provenance_repo / "y"}, fetch_vendors=True
        )


def test_stale_registry_cannot_bake_retired_vendor(tmp_path: Path) -> None:
    """A generated registry from before retirement must fail both bake and check."""
    _write_registry(repo_root=tmp_path, plugins_yaml="")
    vendor_plugins.bake(repo_root=tmp_path)
    (tmp_path / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "demo"},
                "retiredVendors": [dict(RETIRED, repo="owner/example")],
            }
        )
    )
    assert_that(vendor_plugins.check(repo_root=tmp_path)).is_not_zero()
    with pytest.raises(ValueError, match="retired owner/example"):
        load_registry(registry_path=tmp_path / "vendors.yaml")
    with pytest.raises(ValueError, match="non-empty list"):
        vendor_plugins.bake(repo_root=tmp_path)


def test_registry_rejects_malformed_retirement(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A raw registry check must diagnose a missing retired repository."""
    _write_registry(repo_root=tmp_path, plugins_yaml="")
    (tmp_path / "ai-skills.yaml").write_text(
        "apiVersion: ai-skills.dev/v1\npublisher: {id: demo}\nretiredVendors: [{}]\n"
    )
    assert_that(vendor_plugins.check(repo_root=tmp_path)).is_not_zero()
    assert_that(capsys.readouterr().err).contains("retiredVendors", "repo")


def _readme_catalog(root: Path) -> dict[str, object]:
    """Build the authored declarations for the two README fixture skills."""
    _write_fake_repo(repo_root=root)
    return {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": {"id": "demo"},
        "exports": ["core"],
        "packages": [
            {
                "id": "core",
                "name": "Core Workflow",
                "description": "Everyday workflow skills.",
                "capabilities": [
                    {"id": name, "path": f"skills/{name}"} for name in ("alpha", "beta")
                ],
            }
        ],
    }


def test_generated_retirements_and_site_drift(tmp_path: Path) -> None:
    """Both public indexes fail drift checks when a retirement changes."""
    catalog = _readme_catalog(tmp_path)
    (tmp_path / "docs").mkdir()
    pages = [tmp_path / name for name in ("README.md", "docs/README.md")]
    for page in pages:
        with page.open("a") as stream:
            stream.write("\n<!-- retirements:start -->\n<!-- retirements:end -->\n")
    (tmp_path / "ai-skills.yaml").write_text(
        dump_document(
            {
                **catalog,
                "retiredVendors": [RETIRED],
            }
        )
    )
    args = ["--repo-root", str(tmp_path)]
    assert_that(readme.main(args)).is_zero()
    assert_that(readme.main([*args, "--check"])).is_zero()
    for page in reversed(pages):
        assert_that(page.read_text()).contains(
            "## Vendors not shipped",
            PIN,
            RETIRED["date"],
            RETIRED["reason"],
            RETIRED["repo"],
            RETIRED["cause"],
        )
        page.write_text(page.read_text().replace(PIN, "stale"))
        with pytest.raises(SystemExit):
            readme.main([*args, "--check"])
        readme.main(args)


def test_projection_and_explicit_copies_share_the_closure(tmp_path: Path) -> None:
    """An artifact binding removes its explicit skill and a calling agent."""
    tree = _tree(tmp_path / "source", "a", "x", "y", "z")
    (tree / "agents").mkdir()
    (tree / "agents/review.md").write_text("Call a.")
    root = _consumer(
        tmp_path / "consumer",
        [UNSAFE],
        skills=["a", "x", "y", "z"],
        description="Projected tools",
        agents=["review"],
        artifactResources={
            "version": 1,
            "resources": [{"id": "s", "path": "scripts/s.py"}],
            "bindings": {"skill/a": ["s"]},
        },
    )
    manifest = root / "ai-skills.yaml"
    data = read_document(manifest)
    data["vendors"][0]["homepage"] = "https://github.com/upstream/skills"
    manifest.write_text(dump_document(data))
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["agents/review.md", "scripts/s.py", "skills/a"]
    )
    assert_that(_errors(root, tree)).is_empty()
    for name, document in legacy_documents(data).items():
        (root / name).write_text(dump_document(document))
    vendor_plugins.bake(repo_root=root, vendor_trees={"vendor": tree})
    assert_that(vendor_plugins.check(repo_root=root)).is_zero()
    plugin = root / "plugins-baked/skills"
    assert_that((plugin / "agents/review.md").exists()).is_false()
    assert_that((plugin / "skills/a").exists()).is_false()
    assert_that((plugin / "skills/x/SKILL.md").exists()).is_true()


def test_imported_command_closure_survives_provenance_reload(tmp_path: Path) -> None:
    """Command references and agent calls are resolved across packages."""
    tree = _tree(tmp_path / "source", "x", "y", "z")
    (tree / "cmd.md").write_text("python scripts/s.py")
    (tree / "review.md").write_text("Invoke cmd.")
    (tree / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "vendor", "repo": "upstream/skills"},
                "packages": [
                    {
                        "id": "skills",
                        "capabilities": [
                            {"id": name, "path": f"skills/{name}"} for name in "xyz"
                        ],
                    },
                    {
                        "id": "tools",
                        "resources": [{"id": "s", "path": "scripts/s.py"}],
                        "capabilities": [
                            {"id": "cmd", "path": "cmd.md", "role": "workflow"},
                            {"id": "review", "path": "review.md", "role": "specialist"},
                        ],
                    },
                ],
                "exports": ["skills", "tools"],
            }
        )
    )
    root = _consumer(tmp_path / "consumer", [UNSAFE])
    path = root / "ai-skills.yaml"
    manifest = read_document(path)
    del manifest["vendors"][0]["mapping"]
    path.write_text(dump_document(manifest))
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["cmd.md", "review.md", "scripts/s.py"]
    )
    assert_that([item.id.name for item in result.capabilities]).is_equal_to(list("xyz"))
    assert_that(_errors(root, tree)).is_empty()
    assert_that(
        cli.main(["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"])
    ).is_zero()


def test_union_of_disjoint_seeds_triggers_retirement(tmp_path: Path) -> None:
    """Each seed alone is below half and their union exceeds half."""
    tree = _tree(tmp_path / "source", "a", "b", "c")
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path=f"skills/{n}") for n in "ab"]
    )
    assert_that(_errors(root, tree)).contains("2/3 items", "2/3 files")


@pytest.mark.parametrize("invalid", ["opaque", "ambiguous"])
def test_unreadable_or_ambiguous_source_blocks_publication(
    tmp_path: Path, invalid: str
) -> None:
    """No guess is made about opaque bytes or ambiguous short references."""
    tree = _tree(tmp_path / "source", "a", "b", "c")
    root = _consumer(tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]])
    if invalid == "opaque":
        (tree / UNSAFE["path"]).write_bytes(b"\xff")
    else:
        _append(tree, "b", "python s.py")
        (tree / "skills/c/s.py").write_text("exit()")
    assert_that(_errors(root, tree)).is_not_empty()


@pytest.mark.parametrize(
    "rule", [dict(UNSAFE, category="other"), dict(UNSAFE, path="scripts/*")]
)
def test_security_schema_requires_exact_paths(
    tmp_path: Path, rule: dict[str, str]
) -> None:
    """Unknown categories and security globs cannot downgrade to preferences."""
    root = _consumer(tmp_path, [rule])
    with pytest.raises(ValueError, match="schema"):
        load_manifest(root / "ai-skills.yaml")


@pytest.mark.parametrize(
    ("metadata", "message"),
    [
        ({"category": "other"}, "category must be security"),
        ({"category": None}, "category must be security"),
        ({"cause": "accidental"}, "cause requires category"),
        ({"unknown": True}, "path and reason"),
    ],
)
def test_registry_explains_invalid_security_fields(
    metadata: dict[str, object], message: str
) -> None:
    """Invalid security metadata must not be reported as a path or glob error."""
    rule = {"path": "skills/unsafe", "reason": "Unsafe.", **metadata}
    with pytest.raises(ValueError, match=message):
        parse_exclusions([rule], label="vendor")


def test_frontmatter_and_inline_slash_calls(tmp_path: Path) -> None:
    """A preload and a code-span invocation count as dependencies."""
    tree = _tree(tmp_path / "source", "a", "b", "x", "y", "z")
    (tree / "agents").mkdir()
    (tree / "agents/review.md").write_text("---\nskills: [a]\n---\n")
    _append(tree, "b", "Then invoke `/a`.")
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path="skills/a")], agents=["review"]
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["agents/review.md", "skills/a", "skills/b"]
    )


def test_second_alias_cannot_restore_an_unsafe_source(tmp_path: Path) -> None:
    """A second mapping must never undo a security decision."""
    root = _consumer(tmp_path, [UNSAFE])
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["vendors"].append({"id": "copy", "repo": "Upstream/skills", "sha": PIN})
    path.write_text(dump_document(data))
    with pytest.raises(ValueError, match="unique source"):
        load_manifest(path)


def test_required_legal_text_cannot_restore_a_security_exclusion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Automatic license propagation must fail rather than copy unsafe bytes."""
    tree = _tree(tmp_path / "source", "a", "b")
    (tree / "LICENSE").write_text("Unsafe notice")
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path="LICENSE")], extraFiles=["LICENSE"]
    )
    args = ["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"]
    assert_that(cli.main(args)).is_not_zero()
    assert_that(capsys.readouterr().err).contains("required legal text")


@pytest.mark.parametrize(
    "mention",
    [
        "Use the convert-files skill",
        "Delegate to the convert-files skill",
        "Requires convert-files.",
        "See the convert-files skill for details.",
        "Load convert-files first.",
        "First read ../convert-files/reference.md",
        "`convert-files`",
        "/convert-files",
        "[manual](../%63onvert-files/reference.md?q#details)",
        "[manual](convert-files)",
        "Ask the convert-files agent.",
        "Delegate to convert-files.",
        "Use convert-files.",
        'Call the Skill tool with "convert-files".',
        'Call the Skill tool twice, for "other" and "convert-files".',
        "Invoke Skill(convert-files).",
        "Invoke Skill(vendor:convert-files).",
        'Skill(skill="convert-files")',
        "Run /skills:convert-files before this.",
        "Run `/vendor:convert-files` first.",
        "Use the **convert-files** skill.",
        'Use the "convert-files" skill.',
        "See 'convert-files'.",
        "Invoke [convert-files].",
        "Then invokes convert-files.",
        "This skill uses convert-files.",
        "Spawn convert-files.",
    ],
)
def test_named_and_relative_mentions(tmp_path: Path, mention: str) -> None:
    """A retained file must never point to a removed skill or one of its files."""
    tree = _tree(tmp_path / "source", "convert-files", "caller", "x", "y", "z")
    (tree / "skills/convert-files/reference.md").write_text("Notes")
    _append(tree, "caller", mention)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/convert-files")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["skills/caller", "skills/convert-files"]
    )


def test_grill_me_invokes_grilling(tmp_path: Path) -> None:
    """The mattpocock wrapper at 0cf239c must leave with its only dependency."""
    tree = _tree(tmp_path / "source", "grilling", "grill-me", "caller", "x", "y", "z")
    (tree / "skills/grill-me/SKILL.md").write_text(
        "---\nname: grill-me\n"
        "description: A relentless interview to sharpen a plan or design.\n"
        "disable-model-invocation: true\n---\n\n"
        'Call the Skill tool with "grilling".\n'
    )
    _append(tree, "caller", "Run /grill-me.")
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/grilling")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["skills/caller", "skills/grill-me", "skills/grilling"]
    )


def test_allowed_tools_skill_call(tmp_path: Path) -> None:
    """A Skill restriction in frontmatter names a dependency."""
    tree = _tree(tmp_path / "source", "convert-files", "caller", "x", "y")
    (tree / "skills/caller/SKILL.md").write_text(
        "---\nname: caller\ndescription: Fixture.\n"
        "allowed-tools: Skill(convert-files)\n---\nBody."
    )
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/convert-files")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["skills/caller", "skills/convert-files"]
    )


@pytest.mark.parametrize("body", ["Inspect current state:", "Record your decisions."])
def test_plain_prose_is_not_a_dependency(tmp_path: Path, body: str) -> None:
    """Neither an ordinary word nor an alias in prose is a call."""
    tree = _tree(tmp_path / "source", "state", "caller", "x", "y")
    _append(tree, "caller", body)
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="skills/state")],
        renameSkills={"state": "decisions"},
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(["skills/state"])
    assert_that([cap.id.name for cap in result.capabilities]).contains("caller")


@pytest.mark.parametrize(
    "call",
    [
        "import state",
        "from state import main",
        "require('state')",
        "source state",
        "python ../state/state.py",
        "run('/state')",
        'Skill("state")',
        'Skill(skill="state")',
        'invoke("state")',
        'invoke_skill("state")',
        'runSkill("state")',
        'Skill("fixture:state")',
        'Skill(skill="fixture:state")',
        'subprocess.run(["skill", "state"])',
        'subprocess.Popen(["agent", "state"])',
    ],
)
def test_explicit_script_references_remove_callers(tmp_path: Path, call: str) -> None:
    """The variable and data key stay delivered alongside a real excluded call."""
    tree = _tree(tmp_path / "source", "state", "reader", "caller", "other", "safe")
    (tree / "skills/state/state.py").write_text("def main(): pass")
    (tree / "skills/reader/run.py").write_text("state = {}\nstate['state'] = 1\n")
    (tree / "skills/caller/run.py").write_text(call)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/state")])
    output = root / "offline"
    artifact.build(root=root, vendor_roots={"vendor": tree}, destination=output)
    with tarfile.open(output / "vendor--skills.tar") as archive:
        assert_that(archive.getnames()).contains(
            "packages/vendor/skills/skill/reader/SKILL.md",
            "packages/vendor/skills/skill/reader/run.py",
        ).does_not_contain(
            "packages/vendor/skills/skill/state/SKILL.md",
            "packages/vendor/skills/skill/caller/SKILL.md",
        )


@pytest.mark.parametrize(
    ("filename", "body"),
    [
        ("run.py", "# runs state machine"),
        ("run.py", "agent = state"),
        ("run.py", "state = {}"),
        ("run.py", "return cache.get('k')  # uses the state cache"),
        ("run.py", "Skill(state)"),
        ("run.py", "# state agent"),
        ("run.py", '# invoke("state")'),
        ("run.py", 'agent = "state"'),
        ("run.py", """print('invoke("state")')"""),
        ("run.js", '// invoke("state")'),
        ("run.ts", '/* Skill("state") */'),
        ("run.sh", '# if skill "state"; then exit 1; fi'),
        ("run.sh", '# if skill "state"'),
        ("run.sh", 'msg="skill state"'),
        ("run.sh", 'msg="first\nskill state\nlast"'),
        ("run.sh", "msg='first\nskill state\nlast'"),
        ("run.sh", 'echo "skill state"'),
        ("run.sh", "echo skill state"),
        ("run.sh", 'echo skill "state"'),
        ("run.sh", "msg='$(skill state)'"),
        ("run.sh", r'msg="\$(skill state)"'),
    ],
)
def test_script_identifiers_need_a_reference(
    tmp_path: Path, filename: str, body: str
) -> None:
    """Comments, variables and assignments cannot name a skill by accident."""
    tree = _tree(tmp_path / "source", "state", "reader", "x", "y", "z")
    (tree / "skills/reader" / filename).write_text(body)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/state")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(["skills/state"])
    assert_that([cap.id.name for cap in result.capabilities]).contains("reader")


@pytest.mark.parametrize(
    "body",
    [
        'cat <<\'EOF\'\n$(skill "unsafe")\nskill "unsafe"\nEOF',
        'cat <<"EOF"\n`skill unsafe`\nEOF',
        "cat <<\\EOF\n$(skill unsafe)\nEOF",
        'cat <<E"OF"\n$(skill unsafe)\nEOF',
        "cat <<E\\OF\nskill unsafe\nEOF",
        "cat <<EOF\nskill unsafe\n\\$(skill unsafe)\n\\`skill unsafe\\`\nEOF",
        "cat <<-EOF\n EOF\nEOF \n\tskill unsafe\n\tEOF",
        "cat <<ONE <<'TWO'\nexample\nONE\n$(skill unsafe)\nTWO",
        "cat <<EOF\n$(echo 'skill unsafe')\nskill unsafe\nEOF",
    ],
)
def test_heredoc_literals_keep_reader(tmp_path: Path, body: str) -> None:
    """Only executable substitutions in expanding heredocs can name a caller."""
    tree = _tree(tmp_path / "source", "unsafe", "reader", "x", "y")
    (tree / "skills/reader/run.sh").write_text(body)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(["skills/unsafe"])
    assert_that([cap.id.name for cap in result.capabilities]).contains("reader")


@pytest.mark.parametrize(
    "example",
    [
        "```python\nfrom state import helper\n```",
        "~~~python\nimport state\n~~~",
        "```js\nrequire('state')\n```",
        "Run `python -m helper` first.",
        "Run `uv run python -m unsafe.helper` first.",
        "\n    from helper import main",
    ],
)
def test_markdown_imports_only_in_code(tmp_path: Path, example: str) -> None:
    """Only the code example depends on a module in the excluded skill."""
    tree = _tree(tmp_path / "source", "unsafe", "reader", "caller", *list("wxyz"))
    (tree / "skills/unsafe/state.py").write_text("helper = 1")
    (tree / "skills/unsafe/helper.py").write_text("def main(): pass")
    _append(tree, "reader", "Read the value from state before continuing.")
    _append(tree, "reader", "To import state, choose a backup.")
    _append(tree, "caller", example)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["skills/caller", "skills/unsafe"]
    )
    assert_that([cap.id.name for cap in result.capabilities]).contains("reader")


@pytest.mark.parametrize(
    ("filename", "body"),
    [
        ("run.py", "import s"),
        ("run.py", "from s import main"),
        ("run.py", "subprocess.run(['python', '-m', 's'])"),
        ("run.sh", "python -m scripts.s"),
        ("run.js", "require('../../scripts/s')"),
        ("run.md", "[converter](../../scripts/s.py)"),
    ],
)
def test_root_script_references(tmp_path: Path, filename: str, body: str) -> None:
    """Module imports, invocations and Markdown destinations propagate removal."""
    tree = _tree(tmp_path / "source", "b", "x", "y", "z")
    (tree / "skills/b" / filename).write_text(body)
    root = _consumer(tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["scripts/s.py", "skills/b"]
    )


@pytest.mark.parametrize(
    ("filename", "body"),
    [
        ("run.py", "import os, unsafe_helper"),
        ("run.py", "import os.path, unsafe_helper as u"),
        ("run.py", "from pkg import (\n    unsafe_helper,\n)"),
        ("run.py", "from pkg import (\n    other,\n    unsafe_helper,\n)"),
        ("run.py", "importlib.import_module('unsafe_helper')"),
        ("run.py", "__import__('unsafe_helper')"),
        ("run.py", "runpy.run_module('unsafe_helper')"),
        ("run.sh", "skill unsafe"),
        ("run.sh", 'skill "unsafe"'),
        ("run.sh", 'out=$(skill "unsafe")'),
        ("run.sh", "out=\"$(skill 'unsafe')\""),
        ("run.sh", 'out="$(skill "unsafe")"'),
        ("run.sh", 'out="`skill unsafe`"'),
        ("run.sh", 'cat <<EOF\n"\nEOF\nskill "unsafe"'),
        ("run.sh", "cat <<EOF\n'\nEOF\nskill 'unsafe'"),
        ("run.sh", "cat <<EOF\nDon't\nEOF\nskill \"unsafe\"\ncat <<EOF\nIt's\nEOF"),
        ("run.sh", 'cat <<EOF\n"\nEOF\nskill "unsafe"\ncat <<EOF\n"\nEOF'),
        ("run.sh", 'cat <<EOF\n$(skill "unsafe")\nEOF'),
        ("run.sh", 'cat <<-EOF\n\t`skill "unsafe"`\n\tEOF'),
        ("run.sh", 'cat <<-EOF\n\t"\n\tEOF\nskill "unsafe"\ncat <<EOF\n"\nEOF'),
        ("run.sh", 'cat <<\'ONE\' <<TWO\n"\nONE\n# $(echo $(skill "unsafe"))\nTWO'),
        ("run.sh", 'cat <<EOF; skill "unsafe"\nexample\nEOF'),
        ("run.sh", 'cat <<E"OF"\ntext\nEOF\nskill "unsafe"\nE'),
        ("run.sh", 'cat <<END:TEXT\nexample\nEND:TEXT\nskill "unsafe"\nEND'),
        ("run.sh", 'cat <<EOF \\\n; skill "unsafe"\nexample\nEOF'),
        ("run.sh", '((mask = 1 << BITS))\nskill "unsafe"\ncat <<BITS\ntext\nBITS'),
        ("run.sh", 'echo "$((1 << BITS))"\nskill "unsafe"\ncat <<BITS\ntext\nBITS'),
        ("run.sh", 'echo "<<EOF" # <<EOF\nskill "unsafe"\nEOF'),
        ("run.sh", 'msg="first\n<<EOF\nlast"\nskill "unsafe"\nEOF'),
        ("run.sh", "echo $'it\\'s'; skill \"unsafe\""),
        ("run.sh", "echo $'\\\\'; skill \"unsafe\""),
        ("run.sh", 'msg="first\nlast"; skill "unsafe"'),
        ("run.sh", 'if skill "unsafe"; then echo ok; fi'),
        ("run.sh", 'while read line; do agent "unsafe"; done'),
        ("run.sh", 'out=`skill "unsafe"`'),
        ("run.sh", "python -munsafe_helper"),
        ("run.sh", "python -m unsafe_helper"),
        ("run.sh", "bash ~/.claude/skills/unsafe/lib/tool.sh"),
        ("run.md", "Read ~/.claude/skills/unsafe/SKILL.md first"),
        ("run.sh", 'source "$(dirname "$0")/../unsafe/lib/tool.sh"'),
        ("run.sh", 'source "$SKILL_DIR/../unsafe/lib/tool.sh"'),
        ("run.sh", 'bash "$CLAUDE_PLUGIN_ROOT/skills/unsafe/lib/tool.sh"'),
        ("run.js", "require(__dirname + '/../unsafe/index.js')"),
        ("references/guide.md", "python ../unsafe/unsafe_helper.py"),
    ],
)
def test_script_references(tmp_path: Path, filename: str, body: str) -> None:
    """Literal script calls and paths with runtime prefixes reach the unsafe owner."""
    tree = _tree(tmp_path / "source", "unsafe", "runner", *list("abcdef"))
    unsafe = tree / "skills/unsafe"
    (unsafe / "lib").mkdir()
    (unsafe / "lib/tool.sh").write_text("exit 1")
    (unsafe / "index.js").write_text("exit()")
    (unsafe / "unsafe_helper.py").write_text("pass")
    caller = tree / "skills/runner" / filename
    caller.parent.mkdir(exist_ok=True)
    caller.write_text(body)
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe/unsafe_helper.py")]
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([item.path for item in result.excluded]).is_equal_to(
        ["skills/runner", "skills/unsafe"]
    )


@pytest.mark.parametrize(
    "body", ["import skills.unsafe.helper", "from helper import main"]
)
def test_package_import_reaches_initializer(tmp_path: Path, body: str) -> None:
    """Importing a package executes its initializer without naming that file."""
    tree = _tree(tmp_path / "source", "unsafe", "caller", "w", "x", "y", "z")
    package = tree / "skills/unsafe/helper"
    package.mkdir()
    (package / "__init__.py").write_text("def main(): pass")
    (tree / "skills/caller/run.py").write_text(body)
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe/helper/__init__.py")]
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["skills/caller", "skills/unsafe"]
    )


@pytest.mark.parametrize(
    ("sibling", "body"),
    [
        ("helper.py", "import helper"),
        ("helper/__init__.py", "import helper"),
        ("helper.py", "from . import helper"),
        ("core/helper.py", "from core.helper import main"),
    ],
)
def test_sibling_import_precedes_unrelated_module(
    tmp_path: Path, sibling: str, body: str
) -> None:
    """An import beside a local helper must not bind another skill's helper."""
    tree = _tree(tmp_path / "source", "unsafe", "caller", "x", "y")
    (tree / "skills/unsafe/helper.py").write_text("pass")
    local = tree / "skills/caller" / sibling
    local.parent.mkdir(exist_ok=True)
    local.write_text("pass")
    (tree / "skills/caller/run.py").write_text(body)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(["skills/unsafe"])
    assert_that([cap.id.name for cap in result.capabilities]).contains("caller")


@pytest.mark.parametrize(
    ("directory", "body"),
    [
        ("pkg/sub", "from .. import helper"),
        ("pkg/sub", "from ..helper import main"),
        ("pkg/sub/nested", "from ...helper import main"),
    ],
)
def test_parent_import_ignores_sibling(
    tmp_path: Path, directory: str, body: str
) -> None:
    """A same-named sibling must not hide a dependency on a parent resource."""
    tree = _tree(tmp_path / "source", "caller", "x", "y", "z")
    (tree / directory).mkdir(parents=True)
    (tree / "pkg/helper.py").write_text("def main(): pass")
    (tree / directory / "helper.py").write_text("pass")
    (tree / directory / "run.py").write_text(body)
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="pkg/helper.py")],
        artifactResources={
            "version": 1,
            "resources": [
                {"id": "parent-helper", "path": "pkg/helper.py"},
                {"id": "sub-helper", "path": f"{directory}/helper.py"},
                {"id": "runner", "path": f"{directory}/run.py"},
            ],
            "bindings": {"skill/caller": ["parent-helper", "sub-helper", "runner"]},
        },
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["pkg/helper.py", f"{directory}/run.py", "skills/caller"]
    )


@pytest.mark.parametrize("base", ["pkg", "scripts/pkg"])
@pytest.mark.parametrize("module", ["helper.py", "__init__.py"])
def test_dotted_import_tracks_both_search_roots(
    tmp_path: Path, base: str, module: str
) -> None:
    """A runner can load either package, depending on how Python starts it."""
    tree = _tree(tmp_path / "source", "caller", "x", "y", "z")
    resources = {"runner": "scripts/run.py"}
    for prefix, directory in (("root", "pkg"), ("local", "scripts/pkg")):
        (tree / directory).mkdir()
        for name in ("helper", "__init__"):
            path = f"{directory}/{name}.py"
            (tree / path).write_text("pass")
            resources[f"{prefix}-{name.strip('_')}"] = path
    (tree / "scripts/run.py").write_text("import pkg.helper")
    unsafe = f"{base}/{module}"
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path=unsafe)],
        artifactResources={
            "version": 1,
            "resources": [{"id": key, "path": path} for key, path in resources.items()],
            "bindings": {"skill/caller": list(resources)},
        },
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that({row.path for row in result.excluded}).is_equal_to(
        {unsafe, "scripts/run.py", "skills/caller"}
    )


def test_submodule_import_runs_parent_initializer(tmp_path: Path) -> None:
    """A separately owned initializer runs even when only the child is named."""
    tree = _tree(tmp_path / "source", "caller", "x", "y", "z")
    (tree / "pkg").mkdir()
    (tree / "pkg/__init__.py").write_text("pass")
    (tree / "pkg/safe.py").write_text("pass")
    (tree / "skills/caller/run.py").write_text("import pkg.safe")
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="pkg/__init__.py")],
        extraFiles=["pkg/__init__.py", "pkg/safe.py"],
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["pkg/__init__.py", "skills/caller"]
    )


@pytest.mark.parametrize(
    ("body", "shadow"),
    [
        ("from skills.unsafe import helper", "helper.py"),
        ("import skills.unsafe.helper", "skills/unsafe/helper.py"),
    ],
)
def test_qualified_import_ignores_sibling(
    tmp_path: Path, body: str, shadow: str
) -> None:
    """Only the named package supplies the imported helper."""
    tree = _tree(tmp_path / "source", "unsafe", "caller", *list("abcde"))
    (tree / "skills/unsafe/helper.py").write_text("pass")
    local = tree / "skills/caller" / shadow
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("pass")
    (tree / "skills/caller/run.py").write_text(body)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["skills/caller", "skills/unsafe"]
    )


@pytest.mark.parametrize("stem", ["__init__", "__main__", "clean"])
def test_method_names_are_not_imports(tmp_path: Path, stem: str) -> None:
    """Method definitions must not resolve to same-named files in other skills."""
    tree = _tree(tmp_path / "source", "unsafe", "other", "caller", "keep")
    for package in ("unsafe", "other"):
        (tree / "skills" / package / f"{stem}.py").write_text("pass")
    (tree / "skills/caller/tool.py").write_text(
        f"class Tool:\n    def {stem}(self): pass\n"
    )
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe")])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(["skills/unsafe"])
    assert_that([cap.id.name for cap in result.capabilities]).contains("caller")


def test_local_script_cannot_hide_unsafe_root_script(tmp_path: Path) -> None:
    """Changing directory makes the root target reachable despite a local match."""
    tree = _tree(tmp_path / "source", "caller", "x", "y", "z")
    local = tree / "skills/caller/scripts"
    local.mkdir()
    (local / "s.py").write_text("pass")
    _append(tree, "caller", "cd ../..; python scripts/s.py")
    root = _consumer(tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]])
    assert_that(_errors(root, tree)).contains(
        "Cannot resolve security", "skills/caller/SKILL.md"
    )


def test_full_vendor_with_prose_and_assets(tmp_path: Path) -> None:
    """Only indexed callers disappear from a mixed documentation and tools tree."""
    tree = _tree(
        tmp_path / "source",
        "convert",
        "publish",
        "review",
        "test",
        "format",
        "lint",
        "deploy",
    )
    _append(tree, "convert", "[converter](../../scripts/s.py)")
    _append(tree, "publish", "Delegate to the convert skill.")
    _append(
        tree,
        "review",
        "Run the tests. Run npm install. Edit config.js as needed. "
        "Mention @someone. Write to /tmp first. Agent: general",
    )
    (tree / "skills/test/tool.py").write_text(
        "class Tool:\n    @property\n    def path(self): return '/tmp'\n"
    )
    (tree / "skills/format/logo.png").write_bytes(b"\x89PNG\x00\xff")
    (tree / "skills/lint/logo.jpg").write_bytes(b"\xff\xd8\xff")
    root = _consumer(tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that(
        [row.message for row in result.diagnostics if not row.warning]
    ).is_empty()
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["scripts/s.py", "skills/convert", "skills/publish"]
    )
    assert_that({item.id.name for item in result.capabilities}).is_equal_to(
        {"review", "test", "format", "lint", "deploy"}
    )


@pytest.mark.parametrize("by_selector", [True, False])
def test_preference_does_not_inflate_threshold(
    tmp_path: Path, by_selector: bool
) -> None:
    """Six preference omissions leave only four delivered items and files."""
    tree = _tree(tmp_path / "source", *list("abcdefghij"))
    root = _consumer(
        tmp_path / "consumer",
        [
            *[dict(UNSAFE, path=f"skills/{name}") for name in "abc"],
            *[
                (
                    f"vendor/skills:skill/{name}"
                    if by_selector
                    else {"path": f"skills/{name}", "reason": "Not needed."}
                )
                for name in "efghij"
            ],
        ],
    )
    assert_that(_errors(root, tree)).contains(
        "3/4 items", "3/4 files", "retiredVendors"
    )


def test_include_limits_retirement_baseline(tmp_path: Path) -> None:
    """Selecting four skills has the same baseline as excluding the other six."""
    tree = _tree(tmp_path / "source", *list("abcdefghij"))
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path=f"skills/{name}") for name in "abc"],
    )
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["include"] = [f"vendor/skills:skill/{name}" for name in "abcd"]
    path.write_text(dump_document(data))
    assert_that(_errors(root, tree)).contains(
        "3/4 items", "3/4 files", "retiredVendors"
    )


@pytest.mark.parametrize("transitive", [False, True])
def test_retirement_counts_required_items_outside_include(
    tmp_path: Path, transitive: bool
) -> None:
    """The pre-exclusion lock includes the resource and any intermediate skill."""
    tree = _tree(tmp_path / "source", "a", "b", "c", "unused")
    resource = "vendor/skills:resource/s"
    edges = {"c" if transitive else "a": {"resources": [resource]}}
    roots = ["vendor/skills:skill/a", "vendor/skills:skill/b"]
    expected = [*roots, resource]
    if transitive:
        edges["a"] = {"requires": ["vendor/skills:skill/c"]}
        expected.append("vendor/skills:skill/c")
        (tree / "skills/b/notes.md").write_text("Kept with b.")
    root = _consumer(
        tmp_path / "consumer", [], extraFiles=[UNSAFE["path"]], capabilities=edges
    )
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["include"] = roots
    path.write_text(dump_document(data))
    assert_that(
        cli.main(["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"])
    ).is_zero()
    (package,) = json.loads((root / "ai-skills.lock").read_text())["packages"]
    delivered = [item["id"] for item in package["capabilities"] + package["resources"]]
    assert_that(sorted(delivered)).is_equal_to(sorted(expected))

    data["vendors"][0]["exclude"] = [UNSAFE]
    path.write_text(dump_document(data))
    items, files = (
        ("3/4 items", "3/5 files") if transitive else ("2/3 items", "2/3 files")
    )
    assert_that(_errors(root, tree)).contains(items, files, "retiredVendors")


@pytest.mark.parametrize(
    "selector", ["vendor/old", "vendor/old:skill/*", "ids", "exclude"]
)
def test_migrated_retirement_baseline(tmp_path: Path, selector: str) -> None:
    """Both kinds of migrated selector leave four items before security removal."""
    tree = _tree(
        tmp_path / "source", *("abcdefghij" if selector == "exclude" else "abcd")
    )
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path=f"skills/{name}") for name in "abc"],
    )
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["overrides"] = {"migrations": [{"from": "vendor/old", "to": "vendor/skills"}]}
    vendor = data["vendors"][0]
    if selector == "exclude":
        vendor["exclude"].extend(f"vendor/old:skill/{name}" for name in "efghij")
    elif selector == "ids":
        vendor["include"] = [f"vendor/old:skill/{name}" for name in "abcd"]
    else:
        vendor["include"] = [selector]
    path.write_text(dump_document(data))
    assert_that(_errors(root, tree)).contains(
        "3/4 items", "3/4 files", "retiredVendors"
    )


def test_empty_retirement_baseline_fails_closed(tmp_path: Path) -> None:
    """An empty selection cannot establish a safe removal fraction."""
    tree = _tree(tmp_path / "source", "unsafe", "other")
    root = _consumer(
        tmp_path / "consumer", [dict(UNSAFE, path="skills/unsafe"), "vendor/skills"]
    )
    assert_that(_errors(root, tree)).contains("empty retirement baseline")


@pytest.mark.parametrize("cause", [None, "malicious", "compromised"])
def test_active_security_requires_accidental_cause(
    tmp_path: Path, cause: str | None
) -> None:
    """A single hazard below the threshold still needs an explicit attestation."""
    rule = {key: value for key, value in UNSAFE.items() if key != "cause"}
    if cause:
        rule["cause"] = cause
    root = _consumer(tmp_path, [rule])
    digest = manifest_digest(root)
    _consumer(tmp_path, [UNSAFE])
    assert_that(manifest_digest(root)).is_not_equal_to(digest)
    _consumer(tmp_path, [rule])
    with pytest.raises(ValueError, match="retiredVendors" if cause else "cause"):
        load_manifest(root / "ai-skills.yaml")


def test_parent_links_are_inert(tmp_path: Path) -> None:
    """Directory links including the root cannot expose a blocked descendant."""
    tree = _tree(tmp_path, "a", "b")
    upstream = Upstream(
        root=tree,
        origin="github.com/upstream/skills",
        sha=PIN,
        blocked=("skills/a", "scripts/s.py"),
    )
    text = "[scripts](/scripts) [dir](../) [skills](/skills) [root](../../)"
    rendered, records = rewrite_upstream_links(
        text=text,
        source_file=tree / "skills/b/SKILL.md",
        upstream=upstream,
        inside=lambda _: None,
    )
    assert_that(rendered).is_equal_to(text)
    assert_that([item.reason for item in records]).is_equal_to(
        ["security-excluded"] * 4
    )


def test_first_party_resource_cannot_restore_vendor_license(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A safe resource still imposes legal obligations on its pinned origin."""
    tree = _tree(tmp_path / "source", "a", "b")
    (tree / "LICENSE").write_text("Unsafe notice")
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="LICENSE")],
        extraFiles=["LICENSE", "scripts/s.py"],
    )
    _skill(root / "skills/local", "local")
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["packages"] = [
        {
            "id": "local",
            "capabilities": [
                {
                    "id": "local",
                    "path": "skills/local",
                    "resources": ["vendor/skills:resource/s"],
                }
            ],
        }
    ]
    data["exports"] = ["local"]
    data["vendors"][0]["include"] = []
    path.write_text(dump_document(data))
    assert_that(
        cli.main(["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"])
    ).is_not_zero()
    assert_that(capsys.readouterr().err).contains("required legal text")


def test_nested_legal_text_under_blocked_directory(tmp_path: Path) -> None:
    """A legal candidate below a blocked tree must fail before reading it."""
    tree = _tree(tmp_path / "source", "a", "b")
    (tree / "skills/LICENSE").write_text("Unsafe notice")
    root = _consumer(tmp_path / "consumer", [])
    result = load_inventory(root, vendor_roots={"vendor": tree})
    cap = result.capabilities[0]
    hop = LineageHop(
        cap.origin, "vendor", PIN, str(cap.id), str(cap.source_path), cap.tree_digest
    )
    record = replace(
        cap, security_paths=("skills",), lineage=(Lineage(str(cap.id), (hop,)),)
    )
    with pytest.raises(ValueError, match="required legal text"):
        legal_files(
            records=(record,),
            snapshots={("consumer", None): (root, {}), (cap.origin, PIN): (tree, {})},
        )


def test_unrelated_empty_plugin_still_fails(tmp_path: Path) -> None:
    """Only a slice whose own candidates were blocked may be empty."""
    tree = _tree(tmp_path / "source", "a", "b", "c")
    (tree / "empty").mkdir()
    vendor = Vendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        skill_roots=("skills",),
        license="MIT",
        homepage="https://github.com/upstream/skills",
        exclude=parse_exclusions([UNSAFE], label="vendor"),
        plugins=(
            VendorPlugin(
                "tools", "Tools", "skills", "*", extra_files=("scripts/s.py",)
            ),
            VendorPlugin("empty", "Empty", "empty", "*"),
        ),
    )
    with pytest.raises(ValueError, match="ingested no skills or agents"):
        bake_slices(vendor=vendor, vendor_root=tree, output_root=tmp_path / "out")


def test_rename_is_scoped_to_its_plugin_root() -> None:
    """A different slice can block the same basename without losing this rename."""
    plugin = VendorPlugin(
        "tools", "Tools", "safe", "*", rename_skills=(("example", "renamed"),)
    )
    vendor = Vendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        skill_roots=("safe", "unsafe"),
        license="MIT",
        homepage="https://github.com/upstream/skills",
        security=(("unsafe/example", "unsafe/example"),),
    )
    assert_that(filtered_plugin(vendor, plugin).rename_skills).is_equal_to(
        plugin.rename_skills
    )


@pytest.mark.parametrize("change", ["bindings", "capabilities", "closure", "manifest"])
def test_bake_check_rejects_stale_security(tmp_path: Path, change: str) -> None:
    """A change to the graph or truncation of saved rows requires a fresh bake."""
    tree = _tree(tmp_path / "source", "a", "b", "x", "y", "z")
    root = _consumer(
        tmp_path / "consumer",
        [UNSAFE],
        description="Tools",
        artifactResources={
            "version": 1,
            "resources": [{"id": "s", "path": "scripts/s.py"}],
            "bindings": {"skill/a": ["s"]},
        },
    )
    data = read_document(root / "ai-skills.yaml")
    data["vendors"][0]["homepage"] = "https://github.com/upstream/skills"
    (root / "ai-skills.yaml").write_text(dump_document(data))
    for name, document in legacy_documents(data).items():
        (root / name).write_text(dump_document(document))
    vendor_plugins.bake(repo_root=root, vendor_trees={"vendor": tree})
    assert_that(vendor_plugins.check(repo_root=root)).is_zero()
    registry = root / "vendors.yaml"
    data = read_document(registry)
    plugin = data["vendors"][0]["plugins"][0]
    if change == "manifest":
        manifest = root / "ai-skills.yaml"
        data = read_document(manifest)
        package = data["vendors"][0]["mapping"]["packages"][0]
        package["artifactResources"]["bindings"]["skill/b"] = ["s"]
        manifest.write_text(dump_document(data))
    elif change == "closure":
        path = root / "plugins-baked/BAKE.json"
        lock = json.loads(path.read_text())
        lock["vendors"][0]["security"].pop()
        path.write_text(json.dumps(lock))
    else:
        if change == "bindings":
            plugin["artifactResources"]["bindings"]["skill/b"] = ["s"]
        else:
            plugin["capabilities"] = {"b": {"requires": ["vendor/skills:skill/a"]}}
        registry.write_text(dump_document(data))
        # Change the authored input as well so the saved decision is stale.
        manifest = root / "ai-skills.yaml"
        data = read_document(manifest)
        data["vendors"][0]["mapping"]["packages"][0] = plugin
        manifest.write_text(dump_document(data))
    assert_that(vendor_plugins.check(repo_root=root)).is_not_zero()


def test_local_script_import_and_alias_chain(tmp_path: Path) -> None:
    """An import by stem reaches a nested file, its caller and a renamed skill."""
    tree = _tree(
        tmp_path / "source",
        "unsafe",
        "runner",
        "caller",
        "one",
        "two",
        "three",
        "four",
        "five",
    )
    (tree / "skills/unsafe/unsafe_helper.py").write_text("pass")
    (tree / "skills/runner/run.py").write_text("from unsafe_helper import main")
    _append(tree, "caller", "See the renamed-runner skill.")
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="skills/unsafe/unsafe_helper.py")],
        renameSkills={"runner": "renamed-runner"},
    )
    result = load_inventory(root, vendor_roots={"vendor": tree})
    assert_that([row.path for row in result.excluded]).is_equal_to(
        ["skills/caller", "skills/runner", "skills/unsafe"]
    )


@pytest.mark.parametrize(
    "body",
    ["import helper", "from missing.pkg import helper", "from ... import helper"],
)
def test_ambiguous_module_in_kept_script_blocks(tmp_path: Path, body: str) -> None:
    """Ambiguity about a removed Python module cannot silently leave the caller."""
    tree = _tree(tmp_path / "source", "a", "b", "c", "d")
    for name in ("a", "b"):
        (tree / "skills" / name / "helper.py").write_text("pass")
    (tree / "skills/c/run.py").write_text(body)
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/a")])
    assert_that(_errors(root, tree)).contains(
        "Cannot resolve security", "skills/c/run.py"
    )


def test_plugin_emptied_by_its_own_exclusion_is_allowed(tmp_path: Path) -> None:
    """A wildcard slice can lose every one of its own skills to security."""
    tree = _tree(tmp_path / "source", "b", "c")
    _skill(tree / "removed/a", "a")
    vendor = Vendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        skill_roots=("skills", "removed"),
        license="MIT",
        homepage="https://github.com/upstream/skills",
        exclude=parse_exclusions([dict(UNSAFE, path="removed/a")], label="vendor"),
        plugins=(
            VendorPlugin("tools", "Tools", "skills", "*"),
            VendorPlugin("empty", "Empty", "removed", "*"),
        ),
    )
    results = bake_slices(vendor=vendor, vendor_root=tree, output_root=tmp_path / "out")
    assert_that(results[1].ingested_skill_md).is_empty()


def test_downstream_manifest_without_retirements_or_site(tmp_path: Path) -> None:
    """A plugin catalog need not adopt the site layout to use a manifest."""
    (tmp_path / "ai-skills.yaml").write_text(dump_document(_readme_catalog(tmp_path)))
    args = ["--repo-root", str(tmp_path)]
    assert_that(readme.main(args)).is_zero()
    assert_that(readme.main([*args, "--check"])).is_zero()
    assert_that((tmp_path / "docs/README.md").exists()).is_false()
    with (tmp_path / "README.md").open("a") as stream:
        stream.write("\n<!-- retirements:start -->\n")
    with pytest.raises(ValueError, match="markers"):
        readme.main(args)


@pytest.mark.parametrize("field", ["include", "exclude"])
def test_removed_selector_is_known_but_never_selected(
    tmp_path: Path, field: str
) -> None:
    """An exact selector for a removed ID stays valid without selecting its bytes."""
    tree = _tree(tmp_path / "source", "a", "b", "c")
    root = _consumer(tmp_path / "consumer", [dict(UNSAFE, path="skills/a")])
    path = root / "ai-skills.yaml"
    data = read_document(path)
    vendor = data["vendors"][0]
    vendor.setdefault(field, []).append("vendor/skills:skill/a")
    if field == "include":
        vendor[field].append("vendor/skills:skill/b")
    path.write_text(dump_document(data))
    args = ["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"]
    assert_that(cli.main(args)).is_zero()
    lock = (root / "ai-skills.lock").read_text()
    assert_that(lock).contains("skills/b").does_not_contain('"path": "skills/a"')
    vendor[field].append("vendor/skills:skill/not-real")
    path.write_text(dump_document(data))
    assert_that(cli.main(args)).is_not_zero()


def test_explicit_security_selector_under_glob_root(tmp_path: Path) -> None:
    """Offline checks must filter the same concrete paths as wildcard expansion."""
    tree = tmp_path / "source"
    _tree(tree / "plugins/tools", "a", "b", "c")
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="plugins/tools/skills/a")],
        skillsRoot="plugins/*/skills",
        skills=["a", "b", "c"],
        description="Tools",
        renameSkills={"a": "unsafe-renamed", "b": "safe-renamed"},
    )
    manifest = root / "ai-skills.yaml"
    data = read_document(manifest)
    data["vendors"][0]["homepage"] = "https://github.com/upstream/skills"
    data["vendors"][0]["mapping"]["skillRoots"] = ["plugins/*/skills"]
    manifest.write_text(dump_document(data))
    for name, document in legacy_documents(data).items():
        (root / name).write_text(dump_document(document))
    vendor_plugins.bake(repo_root=root, vendor_trees={"vendor": tree})
    assert_that(vendor_plugins.check(repo_root=root)).is_zero()
    skills = root / "plugins-baked/skills/skills"
    assert_that(sorted(item.name for item in skills.iterdir())).is_equal_to(
        ["c", "safe-renamed"]
    )


def test_security_without_plugin_slices(tmp_path: Path) -> None:
    """An index-only vendor has no plugin closure to save or restore."""
    _write_registry(repo_root=tmp_path, plugins_yaml="")
    path = tmp_path / "vendors.yaml"
    data = read_document(path)
    data["vendors"][0]["exclude"] = [UNSAFE]
    path.write_text(dump_document(data))
    vendor_plugins.bake(repo_root=tmp_path)
    assert_that(vendor_plugins.check(repo_root=tmp_path)).is_zero()


def test_nested_resource_cannot_restore_excluded_license(provenance_repo: Path) -> None:
    """Legal lookup must honor an intermediate publisher's decision at the same pin."""
    root = provenance_repo
    (root / "x/LICENSE").write_text("Excluded license")
    path = root / "x/ai-skills.yaml"
    data = read_document(path)
    data["packages"][0]["resources"].append({"id": "license", "path": "LICENSE"})
    path.write_text(dump_document(data))
    path = root / "y/ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["exclude"] = [dict(UNSAFE, path="LICENSE")]
    path.write_text(dump_document(data))
    roots = vendor_roots(root)
    inventory = load_inventory(root / "z", vendor_roots=roots)
    resource = next(
        r for r in inventory.resources if str(r.id) == "x/tools:resource/script"
    )
    with pytest.raises(ValueError, match="required legal text"):
        legal_files(
            records=(resource,),
            snapshots=publications(root=root / "z", vendor_roots=roots),
            security_paths=inventory.security_paths,
        )


@pytest.mark.parametrize("migrated", [False, True])
def test_security_preserves_publisher_dependencies(
    provenance_repo: Path, migrated: bool
) -> None:
    """A local removal must allow nested resources and migrated local requirements."""
    root = provenance_repo
    path = root / "y/ai-skills.yaml"
    data = read_document(path)
    capabilities = data["packages"][0]["capabilities"]
    if migrated:
        capabilities[1]["requires"] = ["y/tools:skill/excel"]
    _skill(root / "y/skills/unsafe", "unsafe")
    capabilities.append({"id": "unsafe", "path": "skills/unsafe"})
    path.write_text(dump_document(data))
    path = root / "z/ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["exclude"] = [dict(UNSAFE, path="skills/unsafe")]
    path.write_text(dump_document(data))
    inventory = load_inventory(root / "z", vendor_roots=vendor_roots(root))
    assert_that([row.path for row in inventory.excluded]).is_equal_to(["skills/unsafe"])
    kept = next(
        c for c in inventory.capabilities if str(c.id) == "y/tools:skill/transformed"
    )
    assert_that([str(item) for item in kept.resources]).contains(
        "x/tools:resource/script"
    )
    if migrated:
        assert_that([str(item) for item in kept.requires]).contains(
            "y/tools:skill/renamed"
        )


@pytest.mark.parametrize(
    "route",
    [
        "xy",
        "yx",
        "include",
        "exclude",
        "different-pin",
        "yw",
        "wy",
        "retired-yw",
        "retired-wy",
    ],
)
def test_security_through_reexports(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A second route cannot restore X's closure or invalidate exact selectors."""

    def publish(name: str, **fields: object) -> Path:
        """Write one publication in the X to Y to Z fixture."""
        root = tmp_path / name
        root.mkdir(exist_ok=True)
        (root / "ai-skills.yaml").write_text(
            dump_document(
                {
                    "apiVersion": "ai-skills.dev/v1",
                    "publisher": {"id": name, "repo": f"fixture/{name}"},
                    **fields,
                }
            )
        )
        return root

    names = ("unsafe", "caller", "outer", "safe", "plain", "other")
    x = _tree(tmp_path / "x", *names)
    capabilities: list[dict[str, object]] = [
        {"id": name, "path": f"skills/{name}"} for name in names
    ]
    unsafe = "x/tools:skill/unsafe"
    capabilities[1]["requires"] = [unsafe]
    capabilities[2]["requires"] = ["x/tools:skill/caller"]
    publish(
        "x", packages=[{"id": "tools", "capabilities": capabilities}], exports=["tools"]
    )
    x_pin = {"id": "x", "repo": "fixture/x", "sha": "a" * 40}
    y_pin: dict[str, object] = {"id": "y", "repo": "fixture/y", "sha": "b" * 40}
    protected: dict[str, object] = {
        **x_pin,
        "exclude": [dict(UNSAFE, path="skills/unsafe")],
    }
    if route == "different-pin":
        x_pin["sha"] = "c" * 40
    siblings = route.endswith(("yw", "wy"))
    nested = siblings or route in ("include", "exclude")
    publish("y", vendors=[protected if nested else x_pin], exports=["x/tools"])
    roots = vendor_roots(tmp_path)
    vendors = [y_pin]
    if siblings:
        local_names = ("inner", "wrapper", "keep")
        _tree(tmp_path / "w", *local_names)
        local: list[dict[str, object]] = [
            {"id": name, "path": f"skills/{name}"} for name in local_names
        ]
        local[0]["requires"] = [unsafe]
        _append(tmp_path / "w", "wrapper", "Invoke skill inner.")
        roots["w"] = publish(
            "w",
            vendors=[x_pin],
            packages=[{"id": "local", "capabilities": local}],
            exports=["x/tools", "local"],
        )
        roots["w/x"] = x
        vendors.insert(
            0 if route.endswith("wy") else 1,
            {
                "id": "w",
                "repo": "fixture/w",
                "sha": "d" * 40,
            },
        )
        if route.startswith("retired"):
            publish("y", retiredVendors=[dict(RETIRED, repo="Fixture/X")])
            del roots["y/x"]
    elif nested:
        y_pin[route] = (
            [unsafe, "x/tools:skill/safe"] if route == "include" else [unsafe]
        )
    else:
        roots["x"] = x
        vendors.insert(0 if route == "xy" else 1, protected)
    z = publish("z", vendors=vendors)

    def fetch(*, vendor: Vendor, dest: Path) -> None:
        """Serve the same pins through the online lock path."""
        shutil.copytree(roots[vendor.id], dest)

    monkeypatch.setattr(vendor_plugins, "_fetch_vendor_tree", fetch)
    args = ["--repo-root", str(z)]
    if route.startswith("retired"):
        with pytest.raises(ValueError, match="retired fixture/x"):
            artifact.build(root=z, vendor_roots=roots, destination=z / "offline")
        assert_that((z / "offline/x--tools.tar").exists()).is_false()
        return
    if route == "different-pin":
        message = "Vendor policy forbids importing fixture/x"
        with pytest.raises(ValueError, match=message):
            load_inventory(z, vendor_roots=roots)
        assert_that(cli.main([*args, "lock"])).is_not_zero()
        assert_that(capsys.readouterr().err).contains(message)
        return

    output = z / "offline"
    artifact.build(root=z, vendor_roots=roots, destination=output)
    with tarfile.open(output / "x--tools.tar") as archive:
        skills = [
            Path(path).parent.name
            for path in archive.getnames()
            if path.endswith("/SKILL.md")
        ]
    expected = ["safe"] if route == "include" else ["other", "plain", "safe"]
    assert_that(skills).is_equal_to(expected)
    expected_ids = [f"x/tools:skill/{name}" for name in expected]
    if siblings:
        with tarfile.open(output / "w--local.tar") as archive:
            assert_that(
                [path for path in archive.getnames() if path.endswith("/SKILL.md")]
            ).is_equal_to(["packages/w/local/skill/keep/SKILL.md"])
        expected_ids.insert(0, "w/local:skill/keep")

    assert_that(cli.main([*args, "lock"])).is_zero()
    lock = read_lock(z / "ai-skills.lock")
    assert_that(
        [item.id for package in lock.packages for item in package.capabilities]
    ).is_equal_to(expected_ids)
    assert_that(cli.main([*args, "build"])).is_zero()


def test_reexport_cannot_rename_a_security_exclusion(provenance_repo: Path) -> None:
    """Y's renamed and transformed copies still originate at X's excluded path."""
    root = provenance_repo
    path = root / "x/ai-skills.yaml"
    data = read_document(path)
    _skill(root / "x/skills/safe", "safe")
    data["packages"][0]["capabilities"].append({"id": "safe", "path": "skills/safe"})
    path.write_text(dump_document(data))
    path = root / "y/ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["exclude"] = [dict(UNSAFE, path="skills/plain")]
    path.write_text(dump_document(data))
    inventory = load_inventory(root / "z", vendor_roots=vendor_roots(root))
    ids = [str(item.id) for item in inventory.capabilities]
    assert_that(ids).contains("x/tools:skill/safe").does_not_contain(
        "y/tools:skill/renamed", "y/tools:skill/transformed"
    )


@pytest.mark.parametrize("route", ["nested", "direct", "sibling"])
def test_renamed_exclusion_removes_local_callers(
    provenance_repo: Path, route: str
) -> None:
    """Y's callers cannot publish a link to a copy of X excluded by Y or Z."""
    root = provenance_repo
    path = root / "x/ai-skills.yaml"
    data = read_document(path)
    _skill(root / "x/skills/safe", "safe")
    data["packages"][0]["capabilities"].append({"id": "safe", "path": "skills/safe"})
    path.write_text(dump_document(data))
    path = root / "y/ai-skills.yaml"
    data = read_document(path)
    caps = data["packages"][0]["capabilities"]
    for name in ("caller", "outer", "keep"):
        _skill(root / "y/skills" / name, name)
        caps.append({"id": name, "path": f"skills/{name}"})
    _append(root / "y", "caller", "[Run](../renamed/SKILL.md)")
    caps[-2]["requires"] = ["y/tools:skill/caller"]
    protected = dict(data["vendors"][0], exclude=[dict(UNSAFE, path="skills/plain")])
    roots = vendor_roots(root)
    if route != "nested":
        # Y can publish local copies without importing X again.
        del data["vendors"], roots["y/x"]
        data["exports"] = ["tools"]
    else:
        data["vendors"][0] = protected
    path.write_text(dump_document(data))
    path = root / "z/ai-skills.yaml"
    data = read_document(path)
    del data["packages"], data["exports"], data["policy"]
    if route == "sibling":
        # The last sibling need not re-export X for its veto to reach Y.
        w = root / "w"
        w.mkdir()
        (w / "ai-skills.yaml").write_text(
            dump_document(
                {
                    "apiVersion": "ai-skills.dev/v1",
                    "publisher": {"id": "w", "repo": "fixture/w"},
                    "vendors": [protected],
                }
            )
        )
        data["vendors"].append({"id": "w", "repo": "fixture/w", "sha": "c" * 40})
        roots.update({"w": w, "w/x": root / "x"})
    elif route == "direct":
        data["vendors"].append(protected)
        roots["x"] = root / "x"
    path.write_text(dump_document(data))
    inventory = load_inventory(root / "z", vendor_roots=roots)
    kept = [item for item in inventory.capabilities if item.id.package.publisher == "y"]
    assert_that([item.id.name for item in kept]).is_equal_to(["keep"])
    for name in ("renamed", "transformed", "caller", "outer"):
        blocked = f"skills/{name}"
        assert_that(kept[0].security_paths).contains(blocked)
        assert_that(inventory.security_paths).contains(
            ("github.com/fixture/y", "b" * 40, blocked)
        )
    output = root / "offline"
    artifact.build(root=root / "z", vendor_roots=roots, destination=output)
    with tarfile.open(output / "y--tools.tar") as archive:
        assert_that(
            [path for path in archive.getnames() if path.endswith("/SKILL.md")]
        ).is_equal_to(["packages/y/tools/skill/keep/SKILL.md"])


@pytest.mark.parametrize("selected", [True, False])
def test_first_party_requirements_in_retirement_baseline(
    tmp_path: Path, selected: bool
) -> None:
    """Only a selected first-party caller contributes its required vendor file."""
    tree = _tree(tmp_path / "source", "unsafe", "unused")
    root = _consumer(
        tmp_path / "consumer",
        [dict(UNSAFE, path="skills/unsafe")],
        extraFiles=["scripts/s.py"],
    )
    _skill(root / "skills/local", "local")
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["include"] = ["vendor/skills:skill/unsafe"]
    data["packages"] = [
        {
            "id": "local",
            "include": ["consumer/local:skill/local"] if selected else [],
            "capabilities": [
                {
                    "id": "local",
                    "path": "skills/local",
                    "resources": ["vendor/skills:resource/s"],
                }
            ],
        }
    ]
    data["exports"] = ["local"]
    path.write_text(dump_document(data))
    if not selected:
        assert_that(_errors(root, tree)).contains("1/1 items", "1/1 files")
        return
    assert_that(
        cli.main(["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"])
    ).is_zero()
    lock = read_lock(root / "ai-skills.lock")
    assert_that(
        [item.id for package in lock.packages for item in package.resources]
    ).is_equal_to(["vendor/skills:resource/s"])


@pytest.mark.parametrize("projected", [False, True])
def test_local_resource_shadows_stale_migration_in_retirement(
    tmp_path: Path, projected: bool
) -> None:
    """A live local resource keeps the vendor baseline at one unsafe skill."""
    tree = _tree(tmp_path / "source", "unsafe", "unused")
    root = _consumer(tmp_path / "consumer", [], extraFiles=["scripts/s.py"])
    _skill(root / "skills/local", "local")
    (root / "notes.md").write_text("Local notes.")
    path = root / "ai-skills.yaml"
    data = read_document(path)
    data["vendors"][0]["include"] = ["vendor/skills:skill/unsafe"]
    local = "consumer/local:resource/notes"
    data["packages"] = [
        {
            "id": "local",
            "capabilities": [
                {"id": "local", "path": "skills/local", "resources": [local]}
            ],
            "resources": [{"id": "notes", "path": "notes.md"}],
        }
    ]
    if projected:
        package = data["packages"][0]
        package["artifactResources"] = {
            "version": 1,
            "resources": package.pop("resources"),
            "bindings": {"skill/local": ["notes"]},
        }
    data["exports"] = ["local"]
    data["overrides"] = {
        "migrations": [{"from": local, "to": "vendor/skills:resource/s"}]
    }
    path.write_text(dump_document(data))
    assert_that(
        cli.main(["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"])
    ).is_zero()
    lock = read_lock(root / "ai-skills.lock")
    assert_that(
        [item.id for package in lock.packages for item in package.resources]
    ).is_equal_to([local])

    data["vendors"][0]["exclude"] = [dict(UNSAFE, path="skills/unsafe")]
    path.write_text(dump_document(data))
    assert_that(_errors(root, tree)).contains(
        "retiredVendors", "1/1 items", "1/1 files"
    )


@pytest.mark.parametrize("order", ["yw", "wy"])
@pytest.mark.parametrize("partial", [["safe"], ["safe", "caller"]])
def test_narrow_sibling_mapping(tmp_path: Path, order: str, partial: list[str]) -> None:
    """Narrow mappings inherit only the affected paths they actually expose."""
    tree = _tree(tmp_path / "source", "unsafe", "caller", "safe", "other")
    _append(tree, "caller", "Run /unsafe.")
    roots: dict[str, Path] = {}
    vendors = []
    for name in order:
        publisher = _consumer(
            tmp_path / name,
            [dict(UNSAFE, path="skills/unsafe")] if name == "y" else [],
            skills="*" if name == "y" else partial,
        )
        path = publisher / "ai-skills.yaml"
        data = read_document(path)
        data["publisher"] = {"id": name, "repo": f"fixture/{name}"}
        path.write_text(dump_document(data))
        roots[name] = publisher
        roots[f"{name}/vendor"] = tree
        vendors.append({"id": name, "repo": f"fixture/{name}", "sha": PIN})
    z = tmp_path / "z"
    z.mkdir()
    (z / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "z"},
                "vendors": vendors,
            }
        )
    )
    output = z / "offline"
    artifact.build(root=z, vendor_roots=roots, destination=output)
    with tarfile.open(output / "vendor--skills.tar") as archive:
        assert_that(
            [
                Path(path).parent.name
                for path in archive.getnames()
                if path.endswith("/SKILL.md")
            ]
        ).is_equal_to(["other", "safe"])
