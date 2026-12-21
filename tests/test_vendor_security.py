"""Security exclusions across inventory, lock, repin and compatibility copies."""

from pathlib import Path

import pytest
from assertpy import assert_that
from repin_helpers import load_case
from test_generate_readme import _write_fake_repo
from test_vendor_exclusions import PIN, REPIN, _consumer, _errors, _skill

from ai_skills_engine import cli
from ai_skills_engine.artifacts.upstream_links import Upstream, rewrite_upstream_links
from ai_skills_engine.bake import vendor_plugins
from ai_skills_engine.generate import readme
from ai_skills_engine.inventory import load_inventory
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.legacy import legacy_documents
from ai_skills_engine.manifest.load import load_manifest, read_document
from ai_skills_engine.repin.compare import compare
from ai_skills_engine.repin.render import render_markdown

UNSAFE = {"path": "scripts/s.py", "reason": "Unsafe overwrite.", "category": "security"}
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
    _append(tree, "keep", "[script](/scripts/s.py) ![caller](../c/SKILL.md)")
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
    assert_that({row.reason for row in result.excluded}).is_equal_to({UNSAFE["reason"]})
    assert_that([cap.id.name for cap in result.capabilities]).is_equal_to(
        ["keep", "x", "y", "z"]
    )
    assert_that(result.resources).is_empty()
    report = render_markdown(
        compare(**load_case(REPIN / "updated.input.json"), excluded=result.excluded)
    )
    assert_that(report).contains(*excluded, "security excluded", UNSAFE["reason"])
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
        *excluded, "SECURITY EXCLUDED", UNSAFE["reason"]
    )
    assert_that((baked / "skills/s.py").exists()).is_false()
    assert_that(
        sorted(path.name for path in (baked / "skills/skills").iterdir())
    ).is_equal_to(["keep", "x", "y", "z"])
    for file in root.rglob("**/keep/SKILL.md"):
        assert_that(file.read_text()).does_not_contain("https://")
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
    del rule["category"]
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
def test_opaque_calls_block_lock(tmp_path: Path, body: str) -> None:
    """An unresolved call anywhere prevents approving a partial graph."""
    tree = _tree(tmp_path / "source", "a", "b")
    _append(tree, "b", body)
    root = _consumer(tmp_path / "consumer", [UNSAFE], extraFiles=[UNSAFE["path"]])
    assert_that(_errors(root, tree)).contains("Cannot resolve security")
    assert_that(
        cli.main(["--repo-root", str(root), "lock", "--vendor-root", f"vendor={tree}"])
    ).is_not_zero()
    assert_that((root / "ai-skills.lock").exists()).is_false()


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


def test_generated_retirements_and_site_drift(tmp_path: Path) -> None:
    """Both public indexes fail drift checks when a retirement changes."""
    _write_fake_repo(repo_root=tmp_path)
    (tmp_path / "docs").mkdir()
    pages = [tmp_path / name for name in ("README.md", "docs/README.md")]
    for page in pages:
        with page.open("a") as stream:
            stream.write("\n<!-- retirements:start -->\n<!-- retirements:end -->\n")
    (tmp_path / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "demo"},
                "retiredVendors": [RETIRED],
            }
        )
    )
    args = ["--repo-root", str(tmp_path)]
    assert_that(readme.main(args)).is_zero()
    assert_that(readme.main([*args, "--check"])).is_zero()
    for page in reversed(pages):
        assert_that(page.read_text()).contains(
            "## Vendors not shipped", PIN, RETIRED["date"], RETIRED["reason"]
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
