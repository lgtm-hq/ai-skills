"""Vendor path exclusions by file, directory or glob, each with a reason (#742).

ADR 0012 section 4: an exclusion removes whole items, carries a reason, and
every item it removes is listed with that reason. Nothing here touches the
network or runs vendor content.
"""

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from repin_helpers import load_case

import ai_skills_engine.bake.vendor_plugins as bake_vendor_plugins
from ai_skills_engine import cli
from ai_skills_engine.artifacts.drift import manifest_digest
from ai_skills_engine.inventory import load_inventory
from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.lockfile import read_lock
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.legacy import legacy_documents, render_legacy
from ai_skills_engine.manifest.load import load_manifest, read_document
from ai_skills_engine.registry.exclusions import (
    MAX_REASON_LENGTH,
    check_exclusion,
    exclusion_for,
    parse_exclusions,
    reject_explicit,
    require_matched,
)
from ai_skills_engine.registry.path_exclusion import PathExclusion
from ai_skills_engine.registry.registry import load_registry
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.repin.compare import compare
from ai_skills_engine.repin.render import render_markdown

ROOT = Path(__file__).resolve().parents[1]
REPIN = Path(__file__).parent / "fixtures" / "repin"
PIN = "0123456789abcdef0123456789abcdef01234567"
EXACT = {"path": "skills/beta/SKILL.md", "reason": "Exact file: beta is a stub."}
DIRECTORY = {"path": "skills/drafts", "reason": "Directory: drafts are unreviewed."}
GLOB = {
    "path": "skills/in-progress/**",
    "reason": "Upstream work in progress; software-factory has invalid frontmatter.",
}
INVALID_FRONTMATTER = "---\nname: software-factory\ndescription: a: b: c\n---\n"


def _skill(directory: Path, name: str, text: str | None = None) -> None:
    """Write one skill directory.

    Args:
        directory: Skill directory to create.
        name: Frontmatter name.
        text: Exact ``SKILL.md`` text, overriding the valid default.
    """
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "SKILL.md").write_text(
        text or f"---\nname: {name}\ndescription: {name} fixture.\n---\nBody.\n",
        encoding="utf-8",
    )


def _vendor_tree(root: Path) -> Path:
    """Create a manifestless vendor with every exclusion target.

    Args:
        root: Directory receiving the tree.

    Returns:
        Vendor tree root.
    """
    _skill(root / "skills/keep", "keep")
    _skill(root / "skills/beta", "beta")
    _skill(root / "skills/drafts/one", "one")
    _skill(
        root / "skills/in-progress/software-factory",
        "software-factory",
        INVALID_FRONTMATTER,
    )
    _skill(root / "template/placeholder", "placeholder")
    (root / "LICENSE").write_text("MIT fixture license.\n", encoding="utf-8")
    return root


def _consumer(root: Path, exclude: list[object], **mapping: object) -> Path:
    """Write a consumer manifest mapping the fixture vendor.

    Args:
        root: Consumer repository to create.
        exclude: The vendor's ``exclude`` list.
        mapping: Overrides for the mapped package declaration.

    Returns:
        Consumer root.
    """
    root.mkdir(parents=True, exist_ok=True)
    vendor: dict[str, Any] = {
        "id": "vendor",
        "repo": "upstream/skills",
        "sha": PIN,
        "license": "MIT",
        "mapping": {
            "skillRoots": ["skills"],
            "packages": [
                {"id": "skills", "skillsRoot": "skills", "skills": "*", **mapping}
            ],
        },
    }
    if exclude:
        vendor["exclude"] = exclude
    (root / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "consumer", "repo": "fixture/consumer"},
                "vendors": [vendor],
                "exports": ["vendor/skills"],
            }
        ),
        encoding="utf-8",
    )
    return root


def _errors(root: Path, vendor: Path) -> str:
    """Collect inventory error messages.

    Args:
        root: Consumer repository.
        vendor: Vendor snapshot.

    Returns:
        Error messages, one per line, warnings omitted.
    """
    result = load_inventory(root, vendor_roots={"vendor": vendor})
    return "\n".join(item.message for item in result.diagnostics if not item.warning)


@pytest.mark.parametrize(
    ("pattern", "path", "marker", "expected"),
    [
        ("skills/beta/SKILL.md", "skills/beta", "SKILL.md", True),
        ("skills/beta/SKILL.md", "skills/beta", None, False),
        ("agents/draft.md", "agents/draft.md", None, True),
        ("skills/drafts", "skills/drafts/one", "SKILL.md", True),
        ("skills/drafts", "skills/drafts-two", "SKILL.md", False),
        ("skills/in-progress/**", "skills/in-progress/a/b", "SKILL.md", True),
        ("skills/*/one", "skills/drafts/one", "SKILL.md", True),
        ("skills/*", "skills/drafts/one", "SKILL.md", True),
        ("skills/Beta", "skills/beta", "SKILL.md", False),
        ("skills/beta/notes.md", "skills/beta", "SKILL.md", False),
    ],
    ids=[
        "exact-marker",
        "exact-marker-needs-skill",
        "exact-file",
        "directory",
        "directory-not-prefix",
        "glob-recursive",
        "glob-segment",
        "glob-ancestor",
        "case-sensitive",
        "never-part-of-item",
    ],
)
def test_exclusion_matches_whole_items(
    pattern: str, path: str, marker: str | None, expected: bool
) -> None:
    """An exact file, a directory or a glob covers an item, never part of one."""
    exclusion = PathExclusion(path=pattern, reason="Fixture.")
    match = exclusion_for(path=path, exclusions=(exclusion,), marker=marker)
    assert_that(match is not None).is_equal_to(expected)


def test_unmatched_exclusion_names_vendor_and_path() -> None:
    """An exclusion that removes nothing fails with the vendor and its path."""
    exclusions = (
        PathExclusion(path="skills/keep", reason="Used."),
        PathExclusion(path="skills/gone/**", reason="Stale."),
    )
    with pytest.raises(
        ValueError, match=r"vendor example: exclusion 'skills/gone/\*\*'"
    ):
        require_matched(
            vendor="example",
            exclusions=exclusions,
            items=(("skills/keep", "SKILL.md"),),
        )


def test_explicit_files_are_not_matched_as_skills() -> None:
    """A ``SKILL.md`` pattern never claims an explicitly listed plain file."""
    exclusions = (PathExclusion(path="**/SKILL.md", reason="Every skill."),)
    reject_explicit(vendor="v", exclusions=exclusions, path="LICENSE", marker=None)
    with pytest.raises(ValueError, match="vendor v: exclusion"):
        reject_explicit(vendor="v", exclusions=exclusions, path="skills/keep")


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("skills/x", ""),
        ("skills/x", "   "),
        ("skills/x", "r" * (MAX_REASON_LENGTH + 1)),
        ("/skills/x", "Absolute."),
        ("skills/../x", "Escape."),
        ("skills/x/", "Trailing slash."),
        ("skills\\x", "Backslash."),
    ],
    ids=["empty", "blank", "long", "absolute", "dotdot", "trailing", "backslash"],
)
def test_check_exclusion_rejects_bad_paths_and_reasons(path: str, reason: str) -> None:
    """Every exclusion needs a canonical relative path and a short reason."""
    with pytest.raises(ValueError, match="vendor v: exclude"):
        check_exclusion(path=path, reason=reason, label="vendor v")


def test_registry_parse_requires_path_and_reason_once() -> None:
    """``vendors.yaml`` accepts only ``{path, reason}`` objects, without repeats."""
    assert_that(parse_exclusions([EXACT], label="vendor v")).is_length(1)
    for value in (["skills/x"], [{"path": "skills/x"}], [DIRECTORY, DIRECTORY]):
        with pytest.raises(ValueError, match="vendor v"):
            parse_exclusions(value, label="vendor v")


@pytest.mark.parametrize(
    ("item", "valid"),
    [
        ("consumer/other:skill/x", True),
        (DIRECTORY, True),
        ({"path": "skills/x"}, False),
        ({"path": "skills/x", "reason": ""}, False),
        ({"path": "skills/x", "reason": "r" * (MAX_REASON_LENGTH + 1)}, False),
        ({"path": "/skills/x", "reason": "Absolute."}, False),
        ({"path": "skills/\u0001x", "reason": "Control."}, False),
        ({"path": "skills/x", "reason": "Fine.", "extra": 1}, False),
    ],
    ids=[
        "string",
        "object",
        "no-reason",
        "empty",
        "long",
        "absolute",
        "control",
        "extra",
    ],
)
def test_schema_accepts_strings_and_reasoned_objects(
    tmp_path: Path, item: object, valid: bool
) -> None:
    """Consumer manifests keep plain strings; objects need a path and a reason."""
    path = _consumer(tmp_path, [item]) / "ai-skills.yaml"
    if valid:
        assert_that(load_manifest(path).vendors[0].exclude).is_length(1)
    else:
        with pytest.raises(ValueError, match="exclude"):
            load_manifest(path)


def test_catalog_rejects_a_plain_string_exclusion(tmp_path: Path) -> None:
    """This catalog's publication fails on a plain-string exclusion, naming it."""
    data = read_document(ROOT / "ai-skills.yaml")
    vendor = next(item for item in data["vendors"] if item["id"] == "mattpocock")
    vendor["exclude"] = ["mattpocock/mattpocock-skills:skill/pr"]
    path = tmp_path / "ai-skills.yaml"
    path.write_text(dump_document(data), encoding="utf-8")
    load_manifest(path)
    with pytest.raises(ValueError, match="for vendor mattpocock"):
        render_legacy(tmp_path)


def test_mattpocock_in_progress_exclusion_can_be_written(tmp_path: Path) -> None:
    """The mattpocock ``in-progress/**`` exclusion (#668) validates and publishes."""
    data = read_document(ROOT / "ai-skills.yaml")
    vendor = next(item for item in data["vendors"] if item["id"] == "mattpocock")
    vendor["exclude"] = [GLOB]
    path = tmp_path / "ai-skills.yaml"
    path.write_text(dump_document(data), encoding="utf-8")
    loaded = next(
        item for item in load_manifest(path).vendors if item.id == "mattpocock"
    )
    assert_that(loaded.exclude_paths).is_length(1)
    registry = tmp_path / "vendors.yaml"
    registry.write_text(
        dump_document(legacy_documents(read_document(path))["vendors.yaml"]),
        encoding="utf-8",
    )
    parsed = next(
        item
        for item in load_registry(registry_path=registry)
        if item.id == "mattpocock"
    )
    assert_that(parsed.exclude).is_equal_to(
        (PathExclusion(path=GLOB["path"], reason=GLOB["reason"]),)
    )


def test_reason_does_not_change_the_manifest_digest(tmp_path: Path) -> None:
    """The lock digests exclusion paths, never their reasons."""
    root = _consumer(tmp_path, [DIRECTORY])
    before = manifest_digest(root)
    _consumer(tmp_path, [{**DIRECTORY, "reason": "Another explanation."}])
    assert_that(manifest_digest(root)).is_equal_to(before)
    _consumer(tmp_path, [{**DIRECTORY, "path": "skills/drafts/one"}])
    assert_that(manifest_digest(root)).is_not_equal_to(before)


def test_inventory_excludes_exact_file_directory_and_glob(tmp_path: Path) -> None:
    """Covered skills leave the inventory and are listed with their reasons."""
    vendor = _vendor_tree(tmp_path / "vendor")
    root = _consumer(tmp_path / "consumer", [EXACT, DIRECTORY, GLOB])
    result = load_inventory(root, vendor_roots={"vendor": vendor})
    assert_that([item for item in result.diagnostics if not item.warning]).is_empty()
    assert_that([str(item.id) for item in result.capabilities]).is_equal_to(
        ["vendor/skills:skill/keep"]
    )
    assert_that(result.excluded).is_equal_to(
        (
            ExcludedItem("vendor", "skills/beta", EXACT["path"], EXACT["reason"]),
            ExcludedItem(
                "vendor", "skills/drafts/one", DIRECTORY["path"], DIRECTORY["reason"]
            ),
            ExcludedItem(
                "vendor",
                "skills/in-progress/software-factory",
                GLOB["path"],
                GLOB["reason"],
            ),
        )
    )
    assert_that(json.loads(result.to_json())["excluded"]).is_length(3)


def test_inventory_excludes_a_manifest_vendor_file(tmp_path: Path) -> None:
    """A vendor's own declared agent file is excluded by its exact path."""
    vendor = tmp_path / "vendor"
    shutil.copytree(ROOT / "tests/fixtures/vendors/manifest", vendor)
    root = tmp_path / "consumer"
    root.mkdir()
    reason = "Exact file: the reviewer agent is not offered."
    (root / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "consumer"},
                "vendors": [
                    {
                        "id": "vendor",
                        "repo": "fixture-org/manifest",
                        "sha": PIN,
                        "exclude": [{"path": "agents/reviewer.md", "reason": reason}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    result = load_inventory(root, vendor_roots={"vendor": vendor})
    identities = [str(item.id) for item in result.capabilities]
    assert_that(identities).contains("fixture-vendor/core:skill/alpha")
    assert_that(identities).does_not_contain("fixture-vendor/crew:specialist/reviewer")
    assert_that(result.excluded).is_equal_to(
        (ExcludedItem("vendor", "agents/reviewer.md", "agents/reviewer.md", reason),)
    )


@pytest.mark.parametrize(
    ("exclude", "mapping", "message"),
    [
        (
            [{"path": "skills/gone", "reason": "Stale."}],
            {},
            "vendor vendor: exclusion 'skills/gone' matches nothing",
        ),
        (
            [{"path": "skills/keep/notes.md", "reason": "Part of a skill."}],
            {},
            "vendor vendor: exclusion 'skills/keep/notes.md' matches nothing",
        ),
        (
            [{"path": "skills/keep", "reason": "Listed."}],
            {"skills": ["keep"]},
            "vendor vendor: exclusion 'skills/keep' covers 'skills/keep'",
        ),
        (
            [{"path": "template/**", "reason": "Listed."}],
            {"extraSkills": ["template/placeholder"]},
            "vendor vendor: exclusion 'template/**' covers 'template/placeholder'",
        ),
        (
            [DIRECTORY, DIRECTORY],
            {},
            "vendor vendor: duplicate exclude path 'skills/drafts'",
        ),
    ],
    ids=["unmatched", "partial", "listed-skill", "extra-skill", "duplicate"],
)
def test_inventory_rejects_unusable_exclusions(
    tmp_path: Path, exclude: list[object], mapping: dict[str, object], message: str
) -> None:
    """Unmatched, partial, duplicate or explicit-item exclusions fail visibly."""
    vendor = _vendor_tree(tmp_path / "vendor")
    shutil.rmtree(vendor / "skills/in-progress")
    root = _consumer(tmp_path / "consumer", exclude, **mapping)
    assert_that(_errors(root, vendor)).contains(message)


def test_inventory_rejects_excluding_a_bound_capability(tmp_path: Path) -> None:
    """Excluding a capability that ``artifactResources`` binds fails, naming it."""
    vendor = _vendor_tree(tmp_path / "vendor")
    shutil.rmtree(vendor / "skills/in-progress")
    root = _consumer(
        tmp_path / "consumer",
        [EXACT],
        artifactResources={
            "version": 1,
            "resources": [{"id": "license", "path": "LICENSE"}],
            "bindings": {"skill/beta": ["license"]},
        },
    )
    assert_that(_errors(root, vendor)).contains(
        "vendor vendor: an exclusion covers 'skills/beta', which artifactResources "
        "binds; remove that binding first"
    )


class _Upstream:
    """Serve one local vendor tree in place of the GitHub fetch."""

    def __init__(self, tree: Path) -> None:
        self.tree = tree

    def fetch(self, *, vendor: Vendor, dest: Path) -> None:
        """Copy the tree instead of downloading it.

        Args:
            vendor: Requested pin.
            dest: Directory receiving the tree.
        """
        del vendor
        shutil.copytree(self.tree, dest)


def test_lock_ignores_a_reason_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing only a reason leaves ``ai-skills.lock`` byte-identical."""
    vendor = _vendor_tree(tmp_path / "vendor")
    monkeypatch.setattr(
        bake_vendor_plugins, "_fetch_vendor_tree", _Upstream(vendor).fetch
    )
    root = _consumer(tmp_path / "consumer", [EXACT, DIRECTORY, GLOB])
    args = ["--repo-root", str(root)]
    assert_that(cli.main([*args, "lock"])).is_zero()
    lock = root / "ai-skills.lock"
    first = lock.read_bytes()
    assert_that(read_lock(lock).vendors[0].filters.exclude).is_equal_to(
        (EXACT["path"], DIRECTORY["path"], GLOB["path"])
    )
    _consumer(
        tmp_path / "consumer",
        [EXACT, {**DIRECTORY, "reason": "A different explanation."}, GLOB],
    )
    assert_that(cli.main([*args, "lock", "--check"])).is_zero()
    assert_that(cli.main([*args, "lock"])).is_zero()
    assert_that(lock.read_bytes()).is_equal_to(first)


def test_lock_fails_on_an_unmatched_exclusion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``lock`` refuses an exclusion that matches nothing, naming it."""
    vendor = _vendor_tree(tmp_path / "vendor")
    monkeypatch.setattr(
        bake_vendor_plugins, "_fetch_vendor_tree", _Upstream(vendor).fetch
    )
    root = _consumer(
        tmp_path / "consumer", [{"path": "skills/gone", "reason": "Stale."}]
    )
    assert_that(cli.main(["--repo-root", str(root), "lock"])).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains(
        "vendor vendor: exclusion 'skills/gone' matches nothing"
    )
    assert_that((root / "ai-skills.lock").exists()).is_false()


def _registry(root: Path, exclude: str, skills: str = '"*"') -> None:
    """Write an isolated ``vendors.yaml`` and ``bundles.yaml``.

    Args:
        root: Repository root.
        exclude: Indented YAML ``exclude`` block, or empty.
        skills: The plugin's ``skills`` value.
    """
    (root / "vendors.yaml").write_text(
        "---\n"
        "vendors:\n"
        "  - id: example-vendor\n"
        "    repo: owner/example\n"
        f'    sha: "{PIN}"\n'
        "    displayRef: latest\n"
        "    skillRoots:\n"
        "      - skills\n"
        f"{exclude}"
        "    plugins:\n"
        "      - id: example-plugin\n"
        "        description: Example vendor plugin.\n"
        "        skillsRoot: skills\n"
        f"        skills: {skills}\n"
        "    license: MIT\n"
        "    homepage: https://github.com/owner/example\n",
        encoding="utf-8",
    )
    (root / "bundles.yaml").write_text(
        "---\ngroups:\n  first:\n    id: first\n    name: First\n"
        "    description: First-party plugin.\n    skills:\n      - branch\n",
        encoding="utf-8",
    )


def _exclude_yaml(*items: dict[str, str]) -> str:
    """Render ``exclude`` entries for ``vendors.yaml``.

    Args:
        items: Exclusions with ``path`` and ``reason``.

    Returns:
        Indented YAML block.
    """
    lines = ["    exclude:\n"]
    for item in items:
        lines.append(f'      - path: "{item["path"]}"\n')
        lines.append(f'        reason: "{item["reason"]}"\n')
    return "".join(lines)


def test_bake_lists_every_undelivered_skill_with_its_cause(tmp_path: Path) -> None:
    """The legacy bake drops covered skills and reports each cause."""
    vendor = _vendor_tree(tmp_path / "vendor-src")
    _skill(vendor / "skills/broken", "broken", "---\nname: broken\nx: a: b\n---\n")
    _registry(tmp_path, _exclude_yaml(EXACT, DIRECTORY, GLOB))
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor}
    )
    skills = tmp_path / "plugins-baked/example-plugin/skills"
    assert_that(sorted(path.name for path in skills.iterdir())).is_equal_to(["keep"])
    coverage = (tmp_path / "plugins-baked/COVERAGE.md").read_text(encoding="utf-8")
    section = coverage.split("## Not delivered\n", 1)[1].split("\n## ", 1)[0]
    assert_that(section.strip().splitlines()[3:]).is_equal_to(
        [
            "- `example-vendor`: EXCLUDED `skills/beta` by `skills/beta/SKILL.md`: "
            + EXACT["reason"],
            (
                "- `example-vendor`: SKIPPED `skills/broken/SKILL.md`: "
                "invalid YAML in SKILL.md frontmatter: mapping values are not "
                'allowed here in "<unicode string>", line 2, column 5: x: a: b ^'
            ),
            "- `example-vendor`: EXCLUDED `skills/drafts/one` by `skills/drafts`: "
            + DIRECTORY["reason"],
            "- `example-vendor`: EXCLUDED `skills/in-progress/software-factory` by "
            "`skills/in-progress/**`: " + GLOB["reason"],
            (
                "- `example-vendor`: SKIPPED `template/placeholder/SKILL.md`: "
                "not declared"
            ),
        ]
    )
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_zero()
    lock_path = tmp_path / "plugins-baked/BAKE.json"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    lock["coverageInputs"]["unusableByVendor"]["ghost-vendor"] = {
        "skills/x/SKILL.md": "Invented."
    }
    lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(1)


@pytest.mark.parametrize(
    ("exclude", "skills", "message"),
    [
        (
            _exclude_yaml({"path": "skills/gone/**", "reason": "Stale."}),
            '"*"',
            r"vendor example-vendor: exclusion 'skills/gone/\*\*' matches nothing",
        ),
        (
            _exclude_yaml({"path": "skills/keep", "reason": "Listed."}),
            "[keep]",
            "vendor example-vendor: exclusion 'skills/keep' covers 'skills/keep'",
        ),
    ],
    ids=["unmatched", "listed"],
)
def test_bake_rejects_unusable_exclusions(
    tmp_path: Path, exclude: str, skills: str, message: str
) -> None:
    """An unmatched or explicit-item exclusion fails the legacy bake."""
    vendor = _vendor_tree(tmp_path / "vendor-src")
    shutil.rmtree(vendor / "skills/in-progress")
    _registry(tmp_path, exclude, skills)
    with pytest.raises(ValueError, match=message):
        bake_vendor_plugins.bake(
            repo_root=tmp_path, vendor_trees={"example-vendor": vendor}
        )
    assert_that((tmp_path / "plugins-baked").exists()).is_false()


def test_repin_coverage_lists_excluded_items() -> None:
    """The re-pin report names each excluded item with its reason."""
    case = load_case(REPIN / "updated.input.json")
    report = compare(
        **case,
        excluded=(
            ExcludedItem(
                "upstream", "skills/beta", "skills/beta/SKILL.md", EXACT["reason"]
            ),
        ),
    )
    lines = [
        (item.subject, item.detail)
        for item in report.coverage
        if item.kind == "not delivered"
    ]
    assert_that(lines).is_equal_to(
        [("skills/beta", "excluded by skills/beta/SKILL.md: " + EXACT["reason"])]
    )
    assert_that(render_markdown(report)).contains(
        "- not delivered `skills/beta` (excluded by skills/beta/SKILL.md: "
        + EXACT["reason"]
        + ")"
    )


def test_repin_coverage_reports_undeclared_skills_below_roots() -> None:
    """An uncovered skill below a declared root is reported as not declared."""
    case = load_case(REPIN / "updated.input.json")
    before, after = case.pop("skill_dirs")
    report = compare(
        **case,
        skill_dirs=(before, (*after, "skills/extra", "elsewhere/other")),
        declared_roots=("skills",),
    )
    assert_that(
        [
            (item.subject, item.detail)
            for item in report.coverage
            if item.kind == "not delivered"
        ]
    ).is_equal_to([("skills/extra", "not declared")])
