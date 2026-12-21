"""Vendor path exclusions by file, directory or glob, each with a reason (#742).

ADR 0012 section 4: an exclusion removes whole items, carries a reason, and
every item it removes is listed with that reason. Nothing here touches the
network or runs vendor content.
"""

import json
import re
import shutil
import time
from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from assertpy import assert_that
from repin_helpers import load_case

import ai_skills_engine.bake.vendor_plugins as bake_vendor_plugins
from ai_skills_engine import cli
from ai_skills_engine.artifacts.drift import manifest_digest
from ai_skills_engine.inventory import load_inventory
from ai_skills_engine.inventory.excluded_item import ExcludedItem
from ai_skills_engine.inventory.exclusions import Declarations, apply_exclusions
from ai_skills_engine.lockfile import dumps, loads, read_lock
from ai_skills_engine.lockmodel.filters import Filters
from ai_skills_engine.manifest.artifact_resources import ArtifactResources
from ai_skills_engine.manifest.capability import Capability
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.identity import Role
from ai_skills_engine.manifest.legacy import legacy_documents, render_legacy
from ai_skills_engine.manifest.load import load_manifest, read_document
from ai_skills_engine.manifest.package import Package
from ai_skills_engine.manifest.resource_record import Resource
from ai_skills_engine.manifest.vendor import Vendor as ManifestVendor
from ai_skills_engine.registry.exclusions import (
    MAX_REASON_LENGTH,
    check_exclusion,
    exclusion_for,
    parse_exclusions,
    reject_explicit,
    require_matched,
)
from ai_skills_engine.registry.path_exclusion import PathExclusion
from ai_skills_engine.registry.plugin_bake import bake_vendor_plugins as bake_slices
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
        ("skills/*/SKILL.md", "skills/beta", "SKILL.md", False),
        ("**/*.md", "skills/beta", "SKILL.md", False),
        ("**/*.md", "agents/draft.md", None, True),
        ("skills/*", "skills/.hidden", "SKILL.md", True),
        ("**/one", "skills/.cache/one", "SKILL.md", True),
        ("skills/.hidden", "skills/.hidden", "SKILL.md", True),
        ("skills/{a,b}", "skills/a", "SKILL.md", False),
        ("skills/{a,b}", "skills/{a,b}", "SKILL.md", True),
        ("skills/!a", "skills/b", "SKILL.md", False),
        ("skills/!a", "skills/!a", "SKILL.md", True),
        ("skills/[!a]*", "skills/beta", "SKILL.md", True),
        ("skills/[!a]*", "skills/alpha", "SKILL.md", False),
        ("skills/?eta", "skills/beta", "SKILL.md", True),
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
        "glob-never-through-marker",
        "markdown-glob-skips-skills",
        "markdown-glob-agent-file",
        "star-matches-dot-directory",
        "double-star-crosses-dot-directory",
        "exact-dot-directory",
        "braces-not-expanded",
        "braces-literal",
        "bang-not-negation",
        "bang-literal",
        "class-negation",
        "class-negation-miss",
        "question-mark",
    ],
)
def test_exclusion_matches_whole_items(
    pattern: str, path: str, marker: str | None, expected: bool
) -> None:
    """An exact file, a directory or a glob covers an item, never part of one."""
    exclusion = PathExclusion(path=pattern, reason="Fixture.")
    match = exclusion_for(path=path, exclusions=(exclusion,), marker=marker)
    assert_that(match is not None).is_equal_to(expected)
    full_match = any(
        candidate.full_match(pattern, case_sensitive=True)
        for candidate in (PurePosixPath(path), *PurePosixPath(path).parents[:-1])
    )
    # The precompiled matcher agrees with ``PurePath.full_match``.
    assert_that(match is not None).is_equal_to(
        full_match or (marker is not None and pattern == f"{path}/{marker}")
    )


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        ("**/*.md", r"exclusion '\*\*/\*\.md' matches 'skills/beta/SKILL\.md'"),
        (
            "skills/*/SKILL.md",
            (
                r"exclusion 'skills/\*/SKILL\.md' matches 'skills/beta/SKILL\.md'; a "
                r"glob must name whole skill directories \(such as 'skills/beta'\), "
                r"never their SKILL\.md"
            ),
        ),
    ],
    ids=["every-markdown", "every-skill-md"],
)
def test_glob_through_skill_md_is_refused(pattern: str, message: str) -> None:
    """A glob reaching skills only through ``SKILL.md`` fails, naming the skill."""
    with pytest.raises(ValueError, match="vendor v: " + message):
        require_matched(
            vendor="v",
            exclusions=(PathExclusion(path=pattern, reason="Fixture."),),
            items=(("skills/beta", "SKILL.md"), ("agents/a.md", None)),
        )


@pytest.mark.parametrize(
    ("pattern", "noun", "item"),
    [
        ("skills/keep/notes.md", "skill", "skills/keep"),
        ("skills/keep/scripts/**", "skill", "skills/keep"),
        ("skills/*/scripts", "skill", "skills/keep"),
        ("shared/data/input.txt", "item", "shared/data"),
    ],
    ids=["file", "glob-below", "glob-across-skills", "resource-directory"],
)
def test_exclusion_inside_a_delivered_item_points_to_the_rule(
    pattern: str, noun: str, item: str
) -> None:
    """A path inside a delivered item fails, pointing at the whole-item rule."""
    with pytest.raises(ValueError) as error:
        require_matched(
            vendor="v",
            exclusions=(PathExclusion(path=pattern, reason="Fixture."),),
            items=(("skills/keep", "SKILL.md"), ("shared/data", None)),
        )
    assert_that(str(error.value)).is_equal_to(
        f"vendor v: exclusion {pattern!r} is inside the delivered {noun} "
        f"{item!r}, and an exclusion never removes part of an item: exclude the "
        f"whole {noun} or drop the exclusion"
    )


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


@pytest.mark.parametrize(
    "pattern", ["**/typo", "skills/**/typo.md"], ids=["leading", "middle"]
)
def test_unmatched_recursive_glob_is_not_inside_an_item(pattern: str) -> None:
    """A ``**`` glob that matches nothing is not blamed on an arbitrary item."""
    with pytest.raises(ValueError) as error:
        require_matched(
            vendor="v",
            exclusions=(PathExclusion(path=pattern, reason="Typo."),),
            items=(("skills/keep", "SKILL.md"), ("agents/a.md", None)),
        )
    assert_that(str(error.value)).is_equal_to(
        f"vendor v: exclusion {pattern!r} matches nothing; it must name a whole "
        "skill, file or directory that the vendor slice would otherwise deliver"
    )


def test_explicit_files_are_not_matched_as_skills() -> None:
    """A ``SKILL.md`` path never claims an explicitly listed plain file."""
    exclusions = (PathExclusion(path="skills/keep/SKILL.md", reason="Stub."),)
    reject_explicit(vendor="v", exclusions=exclusions, path="skills/keep", marker=None)
    with pytest.raises(ValueError, match="vendor v: exclusion"):
        reject_explicit(vendor="v", exclusions=exclusions, path="skills/keep")


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("skills/x", ""),
        ("skills/x", "   "),
        ("skills/x", "r" * (MAX_REASON_LENGTH + 1)),
        ("skills/x", "First line.\n## Forged heading"),
        ("skills/x", "Carriage\rreturn."),
        ("skills/x", "Line\u2028separator."),
        ("skills/x", "C1\x85control."),
        ("/skills/x", "Absolute."),
        ("skills/../x", "Escape."),
        ("skills/x/", "Trailing slash."),
        ("skills\\x", "Backslash."),
        ("skills/\x85x", "C1 control in the path."),
    ],
    ids=[
        "empty",
        "blank",
        "long",
        "newline",
        "carriage-return",
        "line-separator",
        "c1-control",
        "absolute",
        "dotdot",
        "trailing",
        "backslash",
        "path-c1-control",
    ],
)
def test_check_exclusion_rejects_bad_paths_and_reasons(path: str, reason: str) -> None:
    """Every exclusion needs a canonical relative path and a one-line reason."""
    with pytest.raises(ValueError, match="vendor v: exclude"):
        check_exclusion(path=path, reason=reason, label="vendor v")


def test_a_missing_reason_has_its_own_error() -> None:
    """Leaving out the reason says so, instead of a generic shape error."""
    message = (
        "vendor v: exclude 'skills/x' has no reason; every exclusion needs one of "
        "1 to 200 characters saying why it is not delivered"
    )
    with pytest.raises(ValueError, match=re.escape(message)):
        check_exclusion(path="skills/x", reason=None, label="vendor v")
    with pytest.raises(ValueError, match=re.escape(message)):
        parse_exclusions([{"path": "skills/x"}], label="vendor v")


def test_registry_parse_requires_path_and_reason_once() -> None:
    """``vendors.yaml`` accepts only ``{path, reason}`` objects, without repeats."""
    assert_that(parse_exclusions([EXACT], label="vendor v")).is_length(1)
    for value in (
        ["skills/x"],
        [{"path": "skills/x"}],
        [{**EXACT, "extra": 1}],
        [DIRECTORY, DIRECTORY],
    ):
        with pytest.raises(ValueError, match="vendor v"):
            parse_exclusions(value, label="vendor v")


@pytest.mark.parametrize(
    ("item", "message"),
    [
        ("consumer/other:skill/x", None),
        (DIRECTORY, None),
        ({"path": "skills/x"}, "exclude 'skills/x' has no reason"),
        ({"path": "skills/x", "reason": ""}, "needs a reason of 1 to 200"),
        (
            {"path": "skills/x", "reason": "r" * (MAX_REASON_LENGTH + 1)},
            "needs a reason of 1 to 200",
        ),
        (
            {"path": "skills/x", "reason": "One.\n## Forged"},
            "reason must be one line without control characters",
        ),
        (
            {"path": "skills/x", "reason": "One.\u2028Two."},
            "reason must be one line without control characters",
        ),
        (
            {"path": "skills/x", "reason": "Block scalar.\n"},
            "reason must be one line without control characters",
        ),
        ({"path": "/skills/x", "reason": "Absolute."}, "relative, canonical path"),
        ({"path": "skills/\u0001x", "reason": "Control."}, "relative, canonical"),
        (
            {"path": "skills/x", "reason": "Fine.", "extra": 1},
            "path exclusion: 'extra' does not match any of the regexes: '^x-'",
        ),
    ],
    ids=[
        "string",
        "object",
        "no-reason",
        "empty",
        "long",
        "newline",
        "line-separator",
        "trailing-newline",
        "absolute",
        "control",
        "extra",
    ],
)
def test_schema_accepts_strings_and_reasoned_objects(
    tmp_path: Path, item: object, message: str | None
) -> None:
    """Consumer manifests keep plain strings; objects need a path and a reason."""
    path = _consumer(tmp_path, [item]) / "ai-skills.yaml"
    if message is None:
        assert_that(load_manifest(path).vendors[0].exclude).is_length(1)
    else:
        with pytest.raises(ValueError, match=re.escape(message)):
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
            (
                "vendor vendor: exclusion 'skills/keep/notes.md' is inside the "
                "delivered skill 'skills/keep', and an exclusion never removes part of "
                "an item: exclude the whole skill or drop the exclusion"
            ),
        ),
        (
            [{"path": "**/*.md", "reason": "Every Markdown file."}],
            {},
            (
                "vendor vendor: exclusion '**/*.md' matches 'skills/beta/SKILL.md'; a "
                "glob must name whole skill directories (such as 'skills/beta'), never "
                "their SKILL.md"
            ),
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
    ids=[
        "unmatched",
        "inside-skill",
        "markdown-glob",
        "listed-skill",
        "extra-skill",
        "duplicate",
    ],
)
def test_inventory_rejects_unusable_exclusions(
    tmp_path: Path, exclude: list[object], mapping: dict[str, object], message: str
) -> None:
    """Unmatched, partial, duplicate or explicit-item exclusions fail visibly."""
    vendor = _vendor_tree(tmp_path / "vendor")
    shutil.rmtree(vendor / "skills/in-progress")
    root = _consumer(tmp_path / "consumer", exclude, **mapping)
    assert_that(_errors(root, vendor)).contains(message)


_PROJECTION = {
    "version": 1,
    "resources": [
        {"id": "license", "path": "LICENSE"},
        {"id": "data", "path": "shared/data"},
    ],
    "bindings": {"skill/beta": ["license"]},
}


@pytest.mark.parametrize(
    ("exclude", "message"),
    [
        (
            EXACT,
            (
                "vendor vendor: exclusion 'skills/beta/SKILL.md' covers 'skills/beta', "
                "which artifactResources binds; remove that binding first"
            ),
        ),
        (
            {"path": "LICENSE", "reason": "Not needed."},
            (
                "vendor vendor: exclusion 'LICENSE' covers 'LICENSE', which "
                "artifactResources declares; remove it from artifactResources instead"
            ),
        ),
        (
            {"path": "shared", "reason": "Not needed."},
            (
                "vendor vendor: exclusion 'shared' covers 'shared/data', which "
                "artifactResources declares; remove it from artifactResources instead"
            ),
        ),
        (
            {"path": "shared/data/input.txt", "reason": "Not needed."},
            (
                "vendor vendor: exclusion 'shared/data/input.txt' is inside the "
                "delivered item 'shared/data'"
            ),
        ),
    ],
    ids=["bound-capability", "resource-file", "resource-parent", "inside-resource"],
)
def test_inventory_never_drops_artifact_resources(
    tmp_path: Path, exclude: dict[str, str], message: str
) -> None:
    """An exclusion reaching ``artifactResources`` fails instead of shipping it."""
    vendor = _vendor_tree(tmp_path / "vendor")
    shutil.rmtree(vendor / "skills/in-progress")
    (vendor / "shared/data").mkdir(parents=True)
    (vendor / "shared/data/input.txt").write_text("Data.\n", encoding="utf-8")
    root = _consumer(tmp_path / "consumer", [exclude], artifactResources=_PROJECTION)
    assert_that(_errors(root, vendor)).contains(message)


def test_inventory_rejects_removing_a_required_capability(tmp_path: Path) -> None:
    """Excluding what a kept capability requires fails, naming both."""
    vendor = tmp_path / "vendor"
    shutil.copytree(ROOT / "tests/fixtures/vendors/manifest", vendor)
    manifest = vendor / "ai-skills.yaml"
    document = read_document(manifest)
    document["packages"][0]["capabilities"][0]["requires"] = [
        "fixture-vendor/core:skill/beta"
    ]
    manifest.write_text(dump_document(document), encoding="utf-8")
    root = tmp_path / "consumer"
    root.mkdir()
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
                        "exclude": [{"path": "skills/beta", "reason": "Unused."}],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    assert_that(_errors(root, vendor)).contains(
        "vendor vendor: exclusion 'skills/beta' removes "
        "'fixture-vendor/core:skill/beta', which the kept "
        "'fixture-vendor/core:skill/alpha' depends on; exclude both, or drop the "
        "exclusion"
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


def test_lock_and_build_skip_invalid_excluded_manifest_skill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recursive provenance collection must skip excluded skill payloads."""
    vendor = tmp_path / "vendor"
    shutil.copytree(ROOT / "tests/fixtures/vendors/manifest", vendor)
    _skill(vendor / "skills/beta", "beta", INVALID_FRONTMATTER)
    (vendor / "LICENSE").write_text("MIT fixture license.\n", encoding="utf-8")
    monkeypatch.setattr(
        bake_vendor_plugins, "_fetch_vendor_tree", _Upstream(vendor).fetch
    )
    root = tmp_path / "consumer"
    root.mkdir()
    (root / "ai-skills.yaml").write_text(
        dump_document(
            {
                "apiVersion": "ai-skills.dev/v1",
                "publisher": {"id": "consumer", "repo": "fixture/consumer"},
                "vendors": [
                    {
                        "id": "vendor",
                        "repo": "fixture-org/manifest",
                        "sha": PIN,
                        "license": "MIT",
                        "exclude": [{"path": "skills/beta", "reason": "Draft."}],
                    }
                ],
                "exports": ["fixture-vendor/core"],
            }
        ),
        encoding="utf-8",
    )
    args = ["--repo-root", str(root)]
    assert_that(cli.main([*args, "lock"])).is_zero()
    assert_that(cli.main([*args, "build"])).is_zero()
    packages = read_lock(root / "ai-skills.lock").packages
    ids = [item.id for package in packages for item in package.capabilities]
    assert_that(ids).contains("fixture-vendor/core:skill/alpha")
    assert_that(ids).does_not_contain("fixture-vendor/core:skill/beta")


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
    filters = read_lock(lock).vendors[0].filters
    assert_that(filters.exclude).is_empty()
    assert_that(filters.exclude_paths).is_equal_to(
        (EXACT["path"], DIRECTORY["path"], GLOB["path"])
    )
    _consumer(
        tmp_path / "consumer",
        [EXACT, {**DIRECTORY, "reason": "A different explanation."}, GLOB],
    )
    assert_that(cli.main([*args, "lock", "--check"])).is_zero()
    assert_that(cli.main([*args, "lock"])).is_zero()
    assert_that(lock.read_bytes()).is_equal_to(first)


def test_lock_keeps_selectors_and_paths_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Selectors and paths lock in separate lists, even with the same text."""
    vendor = _vendor_tree(tmp_path / "vendor")
    monkeypatch.setattr(
        bake_vendor_plugins, "_fetch_vendor_tree", _Upstream(vendor).fetch
    )
    root = _consumer(tmp_path / "consumer", [EXACT, DIRECTORY, GLOB])
    assert_that(cli.main(["--repo-root", str(root), "lock"])).is_zero()
    lock = read_lock(root / "ai-skills.lock")
    raw = json.loads((root / "ai-skills.lock").read_text(encoding="utf-8"))
    assert_that(raw["vendors"][0]["filters"]).is_equal_to(
        {
            "include": [],
            "exclude": [],
            "excludePaths": [EXACT["path"], DIRECTORY["path"], GLOB["path"]],
        }
    )
    selector = Filters(exclude=("vendor/skills",))
    path = Filters(exclude_paths=("vendor/skills",))
    assert_that(selector).is_not_equal_to(path)
    assert_that(selector.to_json()).does_not_contain_key("excludePaths")
    for filters in (selector, path):
        changed = replace(lock, vendors=(replace(lock.vendors[0], filters=filters),))
        assert_that(loads(dumps(changed)).vendors[0].filters).is_equal_to(filters)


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
                "SKILL.md frontmatter is not valid YAML"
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
    pristine = lock_path.read_text(encoding="utf-8")
    # Vendor frontmatter bytes never reach the shipped report or bake lock.
    for text in (coverage, pristine):
        assert_that(text).does_not_contain("x: a: b")
    for vendor_id, path, cause in (
        ("ghost-vendor", "skills/x/SKILL.md", "SKILL.md has no YAML frontmatter"),
        ("example-vendor", "skills/broken/SKILL.md", "## Forged heading"),
    ):
        lock = json.loads(pristine)
        lock["coverageInputs"]["unusableByVendor"][vendor_id] = {path: cause}
        lock_path.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
        assert_that(bake_vendor_plugins.check(repo_root=tmp_path)).is_equal_to(1)


def test_bake_escapes_reasons_in_coverage(tmp_path: Path) -> None:
    """A reason renders as literal Markdown text in ``COVERAGE.md``."""
    vendor = _vendor_tree(tmp_path / "vendor-src")
    shutil.rmtree(vendor / "skills/in-progress")
    reason = "See `x`, *y*, [link](https://example.test) and <b>!"
    _registry(tmp_path, _exclude_yaml({"path": "skills/beta", "reason": reason}))
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor}
    )
    coverage = (tmp_path / "plugins-baked/COVERAGE.md").read_text(encoding="utf-8")
    assert_that(coverage).contains(
        "- `example-vendor`: EXCLUDED `skills/beta` by `skills/beta`: "
        r"See \`x\`, \*y\*, \[link\](https\://example.test) and \<b\>\!"
    )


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
        (
            _exclude_yaml({"path": "skills/keep/notes.md", "reason": "Part."}),
            '"*"',
            (
                r"exclusion 'skills/keep/notes\.md' is inside the delivered skill "
                r"'skills/keep'.*exclude the whole skill or drop the exclusion"
            ),
        ),
        (
            _exclude_yaml({"path": "skills/keep/notes.md", "reason": "Part."}),
            "[keep]",
            (
                r"exclusion 'skills/keep/notes\.md' is inside the delivered skill "
                r"'skills/keep'"
            ),
        ),
        (
            _exclude_yaml({"path": "**/*.md", "reason": "Every Markdown file."}),
            '"*"',
            (
                r"exclusion '\*\*/\*\.md' matches 'skills/[a-z/-]+/SKILL\.md'; a glob "
                "must name whole skill directories"
            ),
        ),
    ],
    ids=["unmatched", "listed", "inside-skill", "inside-listed-skill", "md-glob"],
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
        [("skills/beta", "excluded by `skills/beta/SKILL.md`: " + EXACT["reason"])]
    )
    assert_that(render_markdown(report)).contains(
        "- not delivered `skills/beta` (excluded by `skills/beta/SKILL.md`: "
        + EXACT["reason"]
        + ")"
    )


def test_repin_coverage_escapes_the_reason() -> None:
    """A reason cannot add Markdown structure to the re-pin report."""
    case = load_case(REPIN / "updated.input.json")
    report = compare(
        **case,
        excluded=(
            ExcludedItem("upstream", "skills/beta", "skills/b`eta", "*Bold* <i>"),
        ),
    )
    assert_that(render_markdown(report)).contains(
        r"- not delivered `skills/beta` (excluded by ``skills/b`eta``: "
        r"\*Bold\* \<i\>)"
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


@pytest.mark.parametrize(
    "pattern",
    ["skills/foo/scripts/run.py", "skills/foo/scripts", "**/scripts/*.py"],
)
def test_imported_resource_inside_kept_skill_cannot_be_excluded(pattern: str) -> None:
    """A separately declared resource would still ship in the skill payload."""
    vendor = ManifestVendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        exclude=(PathExclusion(path=pattern, reason="Unused."),),
    )
    skills = Package(
        id="skills", capabilities=(Capability(id="foo", path="skills/foo"),)
    )
    resources = Package(
        id="tools", resources=(Resource(id="run", path="skills/foo/scripts/run.py"),)
    )
    declarations: Declarations = ((skills, {}), (resources, {}))
    with pytest.raises(ValueError, match="delivered skill 'skills/foo'.*whole skill"):
        apply_exclusions(vendor=vendor, declarations=declarations, imported=True)

    whole = replace(vendor, exclude=(PathExclusion(path="skills/foo", reason="Old."),))
    _, excluded, _ = apply_exclusions(
        vendor=whole, declarations=declarations, imported=True
    )
    assert_that([item.path for item in excluded]).is_equal_to(
        ["skills/foo", "skills/foo/scripts/run.py"]
    )


@pytest.mark.parametrize(
    "item",
    [
        Resource(id="secret", path="shared/secret.md"),
        Capability(id="a", path="shared/agents/a.md", role=Role.SPECIALIST),
        Capability(id="s", path="shared/skills/s"),
    ],
    ids=["resource", "agent", "skill"],
)
def test_exclusion_inside_kept_directory_resource(item: Capability | Resource) -> None:
    """A kept directory ships nested declarations from other packages."""
    vendor = ManifestVendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        exclude=(PathExclusion(path=item.path, reason="Unused."),),
    )
    nested = Package(
        id="nested",
        capabilities=(item,) if isinstance(item, Capability) else (),
        resources=(item,) if isinstance(item, Resource) else (),
    )
    directory = Package(id="data", resources=(Resource(id="data", path="shared"),))
    with pytest.raises(ValueError, match="delivered item 'shared'.*whole item"):
        apply_exclusions(
            vendor=vendor, declarations=((directory, {}), (nested, {})), imported=True
        )


def test_exclusion_of_directory_sibling_with_common_prefix() -> None:
    """A shared name prefix does not make one directory a parent."""
    vendor = ManifestVendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        exclude=(PathExclusion(path="shared-other", reason="Unused."),),
    )
    package = Package(
        id="data",
        resources=(
            Resource(id="data", path="shared"),
            Resource(id="other", path="shared-other"),
        ),
    )
    _, excluded, _ = apply_exclusions(
        vendor=vendor, declarations=((package, {}),), imported=True
    )
    assert_that([entry.path for entry in excluded]).is_equal_to(["shared-other"])


def test_matching_5000_items_against_51_exclusions_is_fast() -> None:
    """Precompiled patterns keep a large vendor well under a second.

    The previous per-call ``full_match`` took about 5 seconds of CPU here; the
    bound leaves several times the measured headroom. CPU time, not wall time,
    so a busy machine running other processes does not fail the test.
    """
    package = Package(
        id="skills",
        capabilities=tuple(
            Capability(
                path=f"group-{group}/skills/skill-{number}", id=f"s{group}-{number}"
            )
            for group in range(50)
            for number in range(100)
        ),
    )
    vendor = ManifestVendor(
        id="vendor",
        repo="upstream/skills",
        sha=PIN,
        exclude=(
            *(
                PathExclusion(path=f"group-{group}/skills/*-99", reason="Stale.")
                for group in range(50)
            ),
            PathExclusion(path="group-0/skills/skill-0/SKILL.md", reason="Stub."),
        ),
    )
    start = time.process_time()
    kept, excluded, _ = apply_exclusions(
        vendor=vendor, declarations=((package, {}),), imported=True
    )
    elapsed = time.process_time() - start
    assert_that(excluded).is_length(51)
    assert_that(kept[0][0].capabilities).is_length(4949)
    assert_that(elapsed).is_less_than(1.5)


def test_exclusion_inside_artifact_directory() -> None:
    """An artifact directory still delivers a separately declared file."""
    nested = Resource(id="input", path="shared/data/input.txt")
    vendor = ManifestVendor(
        id="vendor",
        repo="owner/example",
        sha=PIN,
        exclude=(PathExclusion(path=nested.path, reason="Unused."),),
    )
    package = Package(
        id="data",
        resources=(nested,),
        artifact_resources=ArtifactResources(
            version=1, resources=(Resource(id="data", path="shared/data"),)
        ),
    )
    with pytest.raises(ValueError, match="delivered item 'shared/data'"):
        apply_exclusions(vendor=vendor, declarations=((package, {}),), imported=True)


@pytest.mark.parametrize("selector", ["vendor/data:resource/*", "vendor/data"])
def test_partial_selector_exclusion(selector: str) -> None:
    """One remaining resource cannot satisfy a dependency on both."""
    vendor = ManifestVendor(
        id="vendor",
        repo="owner/example",
        sha=PIN,
        exclude=(PathExclusion(path="input.txt", reason="Unused."),),
    )
    package = Package(
        id="data",
        capabilities=(Capability(id="run", path="skills/run", resources=(selector,)),),
        resources=(
            Resource(id="input", path="input.txt"),
            Resource(id="other", path="other.txt"),
        ),
    )
    with pytest.raises(ValueError, match="vendor/data:resource/input.*depends on"):
        apply_exclusions(vendor=vendor, declarations=((package, {}),), imported=True)


def test_overlapping_slices_reject_excluded_nested_skill(tmp_path: Path) -> None:
    """The parent slice would copy the excluded child before installation."""
    root = tmp_path / "vendor"
    children = "skills/parent/children"
    _skill(root / "skills/parent", "parent")
    _skill(root / children / "nested", "nested")
    _skill(root / children / "other", "other")
    _registry(tmp_path, _exclude_yaml({"path": f"{children}/nested", "reason": "Old."}))
    (vendor,) = load_registry(registry_path=tmp_path / "vendors.yaml")
    (parent,) = vendor.plugins
    child = replace(parent, id="children", skills_root=children)
    output = tmp_path / "plugins-baked"
    with pytest.raises(ValueError, match="delivered skill 'skills/parent'"):
        bake_slices(
            vendor=replace(vendor, plugins=(parent, child)),
            vendor_root=root,
            output_root=output,
        )
    assert_that(output.exists()).is_false()


EXECUTABLE_FRONTMATTER = (
    "---\nname: launcher\ndescription: launcher fixture.\n"
    "permissionMode: bypassPermissions\n---\nBody.\n"
)


def test_inventory_never_gates_an_excluded_executable_skill(tmp_path: Path) -> None:
    """An excluded skill needs no trust grant for its executable frontmatter."""
    vendor = _vendor_tree(tmp_path / "vendor")
    _skill(vendor / "skills/drafts/launcher", "launcher", EXECUTABLE_FRONTMATTER)
    root = _consumer(tmp_path / "consumer", [EXACT, DIRECTORY, GLOB])
    result = load_inventory(root, vendor_roots={"vendor": vendor})
    assert_that([item for item in result.diagnostics if not item.warning]).is_empty()
    assert_that([str(item.id) for item in result.capabilities]).is_equal_to(
        ["vendor/skills:skill/keep"]
    )
    assert_that([item.path for item in result.excluded]).contains(
        "skills/drafts/launcher"
    )


def test_bake_excludes_before_the_executable_frontmatter_gate(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The legacy bake drops an excluded skill without refusing its frontmatter."""
    vendor = _vendor_tree(tmp_path / "vendor-src")
    _skill(vendor / "skills/drafts/launcher", "launcher", EXECUTABLE_FRONTMATTER)
    _registry(tmp_path, _exclude_yaml(EXACT, DIRECTORY, GLOB))
    bake_vendor_plugins.bake(
        repo_root=tmp_path, vendor_trees={"example-vendor": vendor}
    )
    skills = tmp_path / "plugins-baked/example-plugin/skills"
    assert_that(sorted(path.name for path in skills.iterdir())).is_equal_to(["keep"])
    assert_that(capsys.readouterr().out).does_not_contain("executable frontmatter")
