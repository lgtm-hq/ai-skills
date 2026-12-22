"""Re-pin v2 on the lock/artifact model with local fake upstream revisions."""

import json
import os
import shutil
import subprocess  # nosec B404 - local git fixture with fixed argv
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that
from repin_helpers import (
    AFTER,
    BEFORE,
    LINKS_AFTER,
    LINKS_BEFORE,
    NEW_SHA,
    NEWER_SHA,
    NUMERIC_SHA,
    OLD_SHA,
    Tree,
    consumer_document,
    dump_case,
    load_case,
    skill,
)

from ai_skills_engine import artifact, cli
from ai_skills_engine.artifacts.legal import section_header
from ai_skills_engine.bake import vendor_indexes
from ai_skills_engine.lockfile import read_lock
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.repin import catalog
from ai_skills_engine.repin import declined as declined_module
from ai_skills_engine.repin import run as run_module
from ai_skills_engine.repin.change import Change
from ai_skills_engine.repin.compare import COLLISION_CODES, compare
from ai_skills_engine.repin.declined import declined_pr, marker, markers
from ai_skills_engine.repin.index_diff import capabilities
from ai_skills_engine.repin.legal_text import content_digest, revision_free
from ai_skills_engine.repin.render import FILE_CAP, render_json, render_markdown
from ai_skills_engine.repin.report import RepinReport
from ai_skills_engine.repin.run import repin_vendor
from ai_skills_engine.repin.vendor_pin import VendorPin
from ai_skills_engine.vendors import repin as repin_cli

pytest_plugins = ["repin_helpers"]
GOLDEN = Path(__file__).parent / "fixtures/repin"
# Regenerate every golden file from the real offline pipeline (never by hand):
# AI_SKILLS_UPDATE_REPIN_GOLDENS=1 pytest tests/test_repin_vendor.py -k golden
UPDATE_GOLDENS = os.environ.get("AI_SKILLS_UPDATE_REPIN_GOLDENS") == "1"
type Offline = Callable[..., Path]
# beta vanished from skills/ and reappears at two identical candidates.
AMBIGUOUS: Tree = {
    **{key: value for key, value in AFTER.items() if "gamma" not in key},
    "x/beta/SKILL.md": skill("beta", "beta body"),
    "y/beta/SKILL.md": skill("beta", "beta body"),
}
GOLDEN_RUNS: dict[str, tuple[dict[str, Tree], dict[str, Any]]] = {
    "updated": ({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document()),
    "failed": (
        {OLD_SHA: BEFORE, NEW_SHA: AMBIGUOUS},
        consumer_document(skills=["alpha", "beta"]),
    ),
    "links": ({OLD_SHA: LINKS_BEFORE, NEW_SHA: LINKS_AFTER}, consumer_document()),
}


def _files(root: Path) -> dict[str, bytes]:
    """Read every committed-style output of the fixture repository.

    Args:
        root: Repository root.

    Returns:
        Relative path to bytes, excluding nothing but directories.
    """
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _component_ids(root: Path) -> set[str]:
    """List capability IDs recorded in the committed lock.

    Args:
        root: Repository root.

    Returns:
        Locked capability IDs.
    """
    return {
        capability.id
        for package in read_lock(root / "ai-skills.lock").packages
        for capability in package.capabilities
    }


def _vendor(root: Path) -> dict[str, Any]:
    """Read the fixture vendor declaration.

    Args:
        root: Repository root.

    Returns:
        Vendor mapping.
    """
    return dict(read_document(root / "ai-skills.yaml")["vendors"][0])


@pytest.mark.parametrize("name", ["updated", "failed", "links"])
def test_golden_bodies_are_byte_identical(name: str) -> None:
    """Rendering the same indexes twice matches the pinned golden bodies."""
    first = compare(**load_case(GOLDEN / f"{name}.input.json"))
    second = compare(**load_case(GOLDEN / f"{name}.input.json"))
    assert_that(render_markdown(first)).is_equal_to(render_markdown(second))
    assert_that(render_json(first)).is_equal_to(render_json(second))
    assert_that(render_markdown(first)).is_equal_to(
        (GOLDEN / f"{name}.body.md.txt").read_text(encoding="utf-8")
    )
    assert_that(render_json(first)).is_equal_to(
        (GOLDEN / f"{name}.body.json.txt").read_text(encoding="utf-8")
    )


@pytest.mark.parametrize("name", sorted(GOLDEN_RUNS))
def test_pipeline_reproduces_golden_inputs_and_bodies(
    name: str, offline: Offline, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real offline run reproduces the golden input, Markdown and JSON bytes.

    This is also the golden generator: ``AI_SKILLS_UPDATE_REPIN_GOLDENS=1``
    rewrites the three files from the run instead of comparing them.
    """
    # Tar digests embed the engine version; pin it like the artifact fixtures.
    monkeypatch.setattr(artifact, "installed_engine_version", lambda: "0.0.0-fixture")
    captured: list[dict[str, Any]] = []

    def capture(**arguments: Any) -> RepinReport:
        """Record the comparison input of the run.

        Args:
            **arguments: ``compare`` keyword arguments.

        Returns:
            The real comparison.
        """
        captured.append(arguments)
        return compare(**arguments)

    monkeypatch.setattr(run_module, "compare", capture)
    trees, document = GOLDEN_RUNS[name]
    root = offline(trees, document)
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(captured).is_length(1)
    outputs = {
        f"{name}.input.json": dump_case(captured[0]),
        f"{name}.body.md.txt": render_markdown(report),
        f"{name}.body.json.txt": render_json(report),
    }
    for file, text in outputs.items():
        if UPDATE_GOLDENS:
            (GOLDEN / file).write_text(text, encoding="utf-8")
        assert_that(text).described_as(file).is_equal_to(
            (GOLDEN / file).read_text(encoding="utf-8")
        )


def test_body_sections_are_in_fixed_order_without_timestamps() -> None:
    """The body uses the documented section order and ends with the marker."""
    body = (GOLDEN / "updated.body.md.txt").read_text(encoding="utf-8")
    headings = [line for line in body.splitlines() if line.startswith("#")]
    assert_that(headings).is_equal_to(
        [
            "## Vendor re-pin: `example`",
            "### Pin",
            "### SemVer advice (advisory)",
            "### Capabilities",
            "#### Unapplied: identical content at a new ID",
            "### Files",
            "### Rewritten links",
            "### Dead upstream links",
            "### Link target changes",
            "### Resources",
            "### Lineage",
            "### License and notice",
            "### Coverage",
            "### Collisions",
            "### Selectors",
            "### Path drift",
            "### Digests",
        ]
    )
    assert_that(body.rstrip("\n").splitlines()[-1]).is_equal_to(
        marker(vendor="example", revision=NEW_SHA)
    )
    assert_that(body).does_not_match(r"20\d\d-\d\d-\d\d")


def test_pin_move_without_source_change_is_unchanged() -> None:
    """Rewritten URLs move with the pin, yet the capability reports unchanged.

    ADR 0012 section 3: changes are classified from source bytes plus the
    pin-free link records, not from the delivered bytes that embed the pin.
    """
    case = load_case(GOLDEN / "links.input.json")
    before = capabilities(case["before"].index)["example/tools:skill/alpha"]
    after = capabilities(case["after"].index)["example/tools:skill/alpha"]
    report = compare(**case)
    assert_that(before["treeDigest"]).is_not_equal_to(after["treeDigest"])
    assert_that(before["sourceTreeDigest"]).is_equal_to(after["sourceTreeDigest"])
    assert_that([item.subject for item in report.capabilities]).does_not_contain(
        "example/tools:skill/alpha"
    )
    assert_that([item.subject for item in report.files]).does_not_contain(
        "example/tools:skill/alpha"
    )
    assert_that(report.semver.reasons if report.semver else ()).does_not_contain(
        "Content or metadata changed: example/tools:skill/alpha"
    )
    assert_that([item["state"] for item in report.links]).is_equal_to(
        ["rewritten", "rewritten", "dead", "rewritten"]
    )


def test_pin_move_reports_changed_link_target_content() -> None:
    """A target that changes upstream is reported though the skill did not.

    gamma's own bytes are identical at both pins, but the document it links to
    now tells the reader to pipe a download into a shell.
    """
    case = load_case(GOLDEN / "links.input.json")
    before = capabilities(case["before"].index)["example/tools:skill/gamma"]
    after = capabilities(case["after"].index)["example/tools:skill/gamma"]
    report = compare(**case)
    body, document = render_markdown(report), json.loads(render_json(report))
    line = "SKILL.md: ../../docs/setup.md -> docs/setup.md"
    assert_that(before["sourceTreeDigest"]).is_equal_to(after["sourceTreeDigest"])
    assert_that(report.link_targets).is_equal_to(
        (Change(subject="example/tools:skill/gamma", kind="changed", detail=line),)
    )
    assert_that([item.subject for item in report.capabilities]).contains(
        "example/tools:skill/gamma"
    )
    assert_that(body).contains(
        "### Link target changes\n\n- `example/tools:skill/gamma` `" + line + "`"
    )
    assert_that(document["linkTargetChanges"]).is_equal_to(
        [{"subject": "example/tools:skill/gamma", "kind": "changed", "detail": line}]
    )


def test_body_includes_semver_level_and_every_reason() -> None:
    """Every advisory reason from recommend_semver is rendered in both forms."""
    report = compare(**load_case(GOLDEN / "updated.input.json"))
    advice = report.semver
    assert_that(advice).is_not_none()
    level, reasons = getattr(advice, "level", None), getattr(advice, "reasons", ())
    assert_that(level).is_equal_to("major")
    # LICENSE is "MIT\n" at both revisions: the revision-only header of the
    # generated license file is not a license change.
    assert_that(reasons).is_equal_to(
        (
            "Capability added: example/tools:skill/delta",
            "Capability added: example/tools:skill/gamma",
            "Capability removed: example/tools:skill/beta",
            "Content or metadata changed: example/tools:skill/alpha",
        )
    )
    assert_that(report.legal).is_empty()
    markdown = render_markdown(report)
    payload = json.loads(render_json(report))
    assert_that(markdown).contains("Level: **major**")
    for reason in reasons:
        assert_that(markdown).contains(f"- {reason}")
    assert_that(payload["semver"]).is_equal_to(
        {"level": "major", "reasons": list(reasons)}
    )


def test_files_are_capped_in_markdown_and_json() -> None:
    """At most FILE_CAP file lines are listed; the remainder is counted."""
    files = tuple(
        Change(subject="pub/pkg:skill/big", kind="+", detail=f"file-{index:03}.md")
        for index in range(FILE_CAP + 7)
    )
    report = RepinReport(
        pin=VendorPin(
            id="pub",
            repo="owner/pub",
            publisher="pub",
            display_ref="latest",
            old_sha=OLD_SHA,
            new_sha=NEW_SHA,
        ),
        status="updated",
        files=files,
    )
    markdown = render_markdown(report)
    payload = json.loads(render_json(report))
    assert_that(markdown.count("  - `+` ")).is_equal_to(FILE_CAP)
    assert_that(markdown).contains("7 more file change(s) omitted")
    assert_that(payload["files"]).is_length(FILE_CAP)
    assert_that(payload["filesOmitted"]).is_equal_to(7)


def test_legal_text_drops_only_the_revision_header() -> None:
    """Only the generated section header loses its Revision line."""
    sections = (
        b"Origin: github.com/a/b\nRevision: %s\nDeclared license: MIT\n"
        b"\n--- LICENSE ---\nRevision: kept verbatim\n"
        b"\nOrigin: github.com/a/b\nRevision: %s\nDeclared license: MIT\n"
    )
    old = sections % (OLD_SHA.encode(), NEWER_SHA.encode())
    new = sections % (NEW_SHA.encode(), NEW_SHA.encode())
    path = "LICENSES/github.com%2Fa%2Fb.txt"
    stripped = revision_free(path=path, data=new)
    assert_that(stripped).is_equal_to(revision_free(path=path, data=old))
    assert_that(stripped.count(b"Revision: ")).is_equal_to(1)
    assert_that(stripped).contains(b"Revision: kept verbatim\n")
    assert_that(revision_free(path="NOTICE.md", data=new)).is_equal_to(new)
    assert_that(content_digest([stripped, stripped])).is_equal_to(
        content_digest([stripped])
    )
    assert_that(content_digest([stripped])).is_not_equal_to(
        content_digest([stripped.replace(b"verbatim", b"edited")])
    )


@pytest.mark.parametrize("revision", [OLD_SHA, None], ids=["pinned", "local"])
def test_revision_header_matches_the_legal_file_writer(revision: str | None) -> None:
    """The stripper recognizes the header the artifact legal writer renders."""

    def section(value: str | None) -> bytes:
        """Render one section the way ``legal_files`` does."""
        header = section_header(origin="github.com/a/b", revision=value, declared="MIT")
        return (header + "\n--- LICENSE ---\nMIT text\n").encode()

    path = "LICENSES/github.com%2Fa%2Fb.txt"
    stripped = revision_free(path=path, data=section(revision))
    assert_that(stripped).is_equal_to(revision_free(path=path, data=section(NEW_SHA)))
    assert_that(stripped).does_not_contain(b"Revision: ")
    assert_that(stripped.decode("utf-8")).starts_with(
        "Origin: github.com/a/b\nDeclared license: MIT\n"
    )


def test_collisions_are_selected_by_diagnostic_code() -> None:
    """A collision is a diagnostic code, not a word in an unrelated message."""
    case = load_case(GOLDEN / "updated.input.json")
    collision = "selection.namespace-collision skill/alpha: Reserved destination"
    unrelated = "selection.other x: message mentions a collision"
    report = compare(
        **{
            **case,
            "before": replace(case["before"], diagnostics=(unrelated,)),
            "after": replace(case["after"], diagnostics=(collision, unrelated)),
        }
    )
    assert_that(report.collisions).is_equal_to((Change(subject=collision, kind="new"),))
    assert_that(COLLISION_CODES).contains("selection.namespace-collision")


def test_marker_round_trips() -> None:
    """The rendered marker identifies vendor and revision exactly."""
    body = (GOLDEN / "updated.body.md.txt").read_text(encoding="utf-8")
    assert_that(markers(body)).is_equal_to({("example", NEW_SHA)})


def _gh(pulls: list[dict[str, Any]], calls: list[list[str]]) -> Callable[..., str]:
    """Build a fake ``gh`` runner.

    Args:
        pulls: Closed PR records to return.
        calls: Receives each argv.

    Returns:
        Runner.
    """

    def run(argv: list[str]) -> str:
        """Return the closed PR listing.

        Args:
            argv: ``gh`` arguments.

        Returns:
            JSON listing.
        """
        calls.append(argv)
        return json.dumps(pulls)

    return run


def test_declined_lookup_matches_only_the_same_unmerged_revision() -> None:
    """A closed unmerged PR declines R; merged PRs and newer revisions do not."""
    calls: list[list[str]] = []
    runner = _gh(
        [
            {"number": 9, "mergedAt": None, "body": "x", "comments": []},
            {
                "number": 12,
                "mergedAt": None,
                "body": "",
                "comments": [{"body": marker(vendor="example", revision=NEW_SHA)}],
            },
            {
                "number": 11,
                "mergedAt": "2026-10-01T00:00:00Z",
                "body": marker(vendor="example", revision=NEWER_SHA),
                "comments": [],
            },
            {
                "number": 10,
                "mergedAt": None,
                "body": marker(vendor="example", revision=NEW_SHA),
                "comments": [],
            },
        ],
        calls,
    )
    assert_that(
        declined_pr(vendor="example", revision=NEW_SHA, runner=runner)
    ).is_equal_to(10)
    assert_that(
        declined_pr(vendor="example", revision=NEWER_SHA, runner=runner)
    ).is_none()
    assert_that(declined_pr(vendor="other", revision=NEW_SHA, runner=runner)).is_none()
    assert_that(calls[0][:4]).is_equal_to(["pr", "list", "--state", "closed"])


def test_declined_lookup_warns_when_the_closed_pr_window_is_full(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A full ``gh pr list`` page is reported instead of truncating silently."""
    pulls: list[dict[str, Any]] = [
        {"number": number, "mergedAt": None, "body": "", "comments": []}
        for number in range(200)
    ]
    assert_that(
        declined_pr(vendor="example", revision=NEW_SHA, runner=_gh(pulls, []))
    ).is_none()
    assert_that(capsys.readouterr().err).contains("only the 200 most recent")
    assert_that(
        declined_pr(vendor="example", revision=NEW_SHA, runner=_gh(pulls[1:], []))
    ).is_none()
    assert_that(capsys.readouterr().err).is_empty()


def test_declined_revision_is_skipped_but_a_newer_one_proceeds(
    offline: Offline,
) -> None:
    """A declined revision never reopens; a newer revision re-pins normally."""
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: AFTER, NEWER_SHA: AFTER}, consumer_document()
    )
    before = _files(root)
    lookups: list[tuple[str, str]] = []

    def declined(vendor: str, revision: str) -> int | None:
        lookups.append((vendor, revision))
        return 41 if revision == NEW_SHA else None

    skipped = repin_vendor(
        root=root, vendor_id="example", revision=NEW_SHA, declined=declined
    )
    assert_that(skipped.status).is_equal_to("declined")
    assert_that(_files(root)).is_equal_to(before)
    assert_that(render_markdown(skipped)).contains("declined").does_not_contain(
        "ai-skills-repin"
    )
    updated = repin_vendor(
        root=root, vendor_id="example", revision=NEWER_SHA, declined=declined
    )
    assert_that(updated.status).is_equal_to("updated")
    assert_that(_vendor(root)["sha"]).is_equal_to(NEWER_SHA)
    assert_that(lookups).is_equal_to([("example", NEW_SHA), ("example", NEWER_SHA)])


def test_cli_skip_declined_queries_gh(
    offline: Offline,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The public CLI consults closed PRs and logs the skipped revision."""
    root = offline({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document())
    calls: list[list[str]] = []
    monkeypatch.setattr(
        declined_module,
        "run_gh",
        _gh(
            [
                {
                    "number": 7,
                    "mergedAt": None,
                    "body": marker(vendor="example", revision=NEW_SHA),
                }
            ],
            calls,
        ),
    )
    before = _files(root)
    status = cli.main(
        [
            "--repo-root",
            str(root),
            "repin",
            "--vendor",
            "example",
            "--revision",
            NEW_SHA,
            "--skip-declined",
        ]
    )
    assert_that(status).is_zero()
    assert_that(calls).is_length(1)
    assert_that(capsys.readouterr().err).contains("declined in closed PR #7")
    assert_that(_files(root)).is_equal_to(before)


def test_repin_updates_pin_lock_and_reports_delta(offline: Offline) -> None:
    """A clean re-pin moves the pin, rewrites the lock and diffs the indexes."""
    root = offline({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document())
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.status).is_equal_to("updated")
    assert_that(_vendor(root)["sha"]).is_equal_to(NEW_SHA)
    assert_that(
        [item.sha for item in read_lock(root / "ai-skills.lock").vendors]
    ).is_equal_to([NEW_SHA])
    assert_that(_component_ids(root)).contains(
        "example/tools:skill/delta", "example/tools:skill/gamma"
    ).does_not_contain("example/tools:skill/beta")
    assert_that((root / "vendors.yaml").exists()).is_false()
    assert_that((root / "npm/ai-skills/data/vendors.json").read_text()).contains(
        NEW_SHA
    )
    assert_that(report.unapplied_moves).is_equal_to(
        (
            Change(
                subject="example/tools:skill/beta",
                kind="identical-content",
                detail="example/tools:skill/gamma",
            ),
        )
    )
    assert_that([item.kind for item in report.capabilities]).does_not_contain("renamed")
    assert_that(cli.main(["--repo-root", str(root), "lock", "--check"])).is_zero()

    def engine_independent(body: str) -> list[str]:
        """Drop tar digests, which embed the installed engine version."""
        return [line for line in body.splitlines() if "artifactDigest" not in line]

    def engine_independent_json(body: str) -> dict[str, Any]:
        """Drop tar digest entries from the JSON body."""
        payload: dict[str, Any] = json.loads(body)
        payload["digests"] = [
            item for item in payload["digests"] if item["kind"] != "artifactDigest"
        ]
        return payload

    assert_that(engine_independent(render_markdown(report))).is_equal_to(
        engine_independent((GOLDEN / "updated.body.md.txt").read_text(encoding="utf-8"))
    )
    assert_that(engine_independent_json(render_json(report))).is_equal_to(
        engine_independent_json(
            (GOLDEN / "updated.body.json.txt").read_text(encoding="utf-8")
        )
    )


@pytest.mark.parametrize("revised", [False, True], ids=["same-text", "new-text"])
def test_license_section_ignores_the_revision_header(
    offline: Offline, revised: bool
) -> None:
    """A bare pin bump is no legal change; a real LICENSE edit still advises patch."""
    tree = {**BEFORE, "LICENSE": "MIT, revised text\n"} if revised else BEFORE
    root = offline({OLD_SHA: BEFORE, NEW_SHA: tree}, consumer_document())
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.status).is_equal_to("updated")
    assert_that(_vendor(root)["sha"]).is_equal_to(NEW_SHA)
    advice = report.semver
    level = getattr(advice, "level", None)
    reasons: tuple[str, ...] = getattr(advice, "reasons", ())
    markdown = render_markdown(report)
    section = markdown.split("### License and notice\n", 1)[1].split("###", 1)[0]
    if revised:
        assert_that(level).is_equal_to("patch")
        assert_that(reasons).contains("License or notice content changed")
        assert_that(report.legal).contains(
            Change(subject="LICENSES/github.com%2Fowner%2Fexample.txt", kind="changed")
        )
        assert_that(section).contains("changed `LICENSES/github.com%2Fowner%2Fexample")
    else:
        assert_that(level).is_equal_to("none")
        assert_that(reasons).is_empty()
        assert_that(report.legal).is_empty()
        assert_that(report.capabilities).is_empty()
        assert_that(section.strip()).is_equal_to("None.")


def test_unchanged_pin_writes_nothing(offline: Offline) -> None:
    """Re-pinning to the current revision reports no delta and writes nothing."""
    root = offline({OLD_SHA: BEFORE}, consumer_document())
    before = _files(root)
    report = repin_vendor(root=root, vendor_id="example", revision=OLD_SHA)
    assert_that(report.status).is_equal_to("unchanged")
    assert_that(render_markdown(report)).contains("Pin already current")
    assert_that(_files(root)).is_equal_to(before)


def test_unaccepted_mapping_scaffold_is_never_repinned(offline: Offline) -> None:
    """repin refuses an unreviewed consumer-asserted mapping, like ``lock``."""
    root = offline({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document())
    document = read_document(root / "ai-skills.yaml")
    document["vendors"][0]["x-mapping-scaffold"] = True
    (root / "ai-skills.yaml").write_text(dump_document(document), encoding="utf-8")
    before = _files(root)
    with pytest.raises(ValueError, match="mapping scaffold not accepted"):
        repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(_files(root)).is_equal_to(before)


@pytest.mark.parametrize(
    ("tree", "skills", "expected"),
    [
        (
            {**BEFORE, "skills/beta/SKILL.md": None, "moved/beta/SKILL.md": "beta"},
            ["alpha", "beta"],
            {"skills": ["alpha"], "extraSkills": ["moved/beta"]},
        ),
        (
            {
                "pkg/skills/alpha/SKILL.md": skill("alpha", "alpha body"),
                "pkg/skills/beta/SKILL.md": skill("beta", "beta body"),
                "LICENSE": "MIT\n",
            },
            ["alpha", "beta"],
            {"skillsRoot": "pkg/skills", "skills": ["alpha", "beta"]},
        ),
    ],
    ids=["skill-move", "root-move"],
)
def test_unique_move_is_reconciled_without_changing_ids(
    offline: Offline,
    tree: dict[str, str | None],
    skills: list[str],
    expected: dict[str, Any],
) -> None:
    """Exactly one identical same-name candidate rewrites the mapping path."""
    moved = {
        key: (skill("beta", "beta body") if value == "beta" else value)
        for key, value in tree.items()
        if value is not None
    }
    root = offline({OLD_SHA: BEFORE, NEW_SHA: moved}, consumer_document(skills=skills))
    ids = _component_ids(root)
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.action_required).is_empty()
    package = _vendor(root)["mapping"]["packages"][0]
    for key, value in expected.items():
        assert_that(package[key]).is_equal_to(value)
    assert_that(_component_ids(root)).is_equal_to(ids)
    assert_that([item.status for item in report.drift]).contains("reconciled")
    assert_that(render_markdown(report)).contains("reconciled `mapping.")


@pytest.mark.parametrize(
    ("extra", "status", "candidates"),
    [
        (
            {"x/beta/SKILL.md": "beta", "y/beta/SKILL.md": "beta"},
            "ambiguous",
            ("x/beta", "y/beta"),
        ),
        ({}, "missing", ()),
    ],
    ids=["ambiguous", "missing"],
)
def test_ambiguous_or_missing_move_fails_and_lists_candidates(
    offline: Offline,
    extra: dict[str, str],
    status: str,
    candidates: tuple[str, ...],
) -> None:
    """Zero or several candidates fail closed, list them and write nothing."""
    tree = {key: value for key, value in BEFORE.items() if "beta" not in key}
    tree.update({key: skill("beta", "beta body") for key in extra})
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: tree}, consumer_document(skills=["alpha", "beta"])
    )
    before = _files(root)
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.status).is_equal_to("failed")
    assert_that([(item.status, item.candidates) for item in report.drift]).contains(
        (status, candidates)
    )
    body = render_markdown(report)
    assert_that(body).contains("### Action required", "'beta'")
    for candidate in candidates:
        assert_that(body).contains(candidate)
    assert_that(_files(root)).is_equal_to(before)


def test_dead_selector_fails_and_names_the_selector(offline: Offline) -> None:
    """An include selector matching nothing at the new revision fails the re-pin."""
    selector = "example/tools:skill/beta"
    tree = {key: value for key, value in BEFORE.items() if "beta" not in key}
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: tree},
        consumer_document(include=["example/tools:skill/alpha", selector]),
        legacy=False,
    )
    before = _files(root)
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.status).is_equal_to("failed")
    assert_that("\n".join(report.action_required)).contains(
        f"Dead selector include: {selector!r}"
    )
    assert_that([(item.selector, item.status) for item in report.selectors]).contains(
        (selector, "dead")
    )
    assert_that(_files(root)).is_equal_to(before)


def test_declared_rename_rewrites_selectors(offline: Offline) -> None:
    """A consumer migration renames the mapped selector and include selector."""
    migration = {"from": "example/tools:skill/beta", "to": "example/tools:skill/gamma"}
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: AFTER},
        consumer_document(
            skills=["alpha", "beta"],
            include=["example/tools:skill/alpha", "example/tools:skill/beta"],
            overrides={"migrations": [migration]},
        ),
        legacy=False,
    )
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.action_required).is_empty()
    vendor = _vendor(root)
    assert_that(vendor["mapping"]["packages"][0]["skills"]).is_equal_to(
        ["alpha", "gamma"]
    )
    assert_that(vendor["include"]).is_equal_to(
        ["example/tools:skill/alpha", "example/tools:skill/gamma"]
    )
    assert_that(report.capabilities).contains(
        Change(
            subject="example/tools:skill/beta",
            kind="renamed",
            detail="example/tools:skill/gamma (consumer)",
        )
    )
    assert_that(report.unapplied_moves).is_empty()
    assert_that({item.status for item in report.selectors}).contains("renamed")


def test_undeclared_identical_move_is_reported_never_applied(offline: Offline) -> None:
    """Identical content under a new name is listed, and its selector fails."""
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document(skills=["alpha", "beta"])
    )
    before = _files(root)
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.status).is_equal_to("failed")
    assert_that(report.unapplied_moves).contains(
        Change(subject="skills/beta", kind="identical-content", detail="skills/gamma")
    )
    assert_that("\n".join(report.action_required)).contains("'beta'")
    assert_that(render_markdown(report)).contains(
        "#### Unapplied: identical content at a new ID", "`skills/gamma`"
    )
    assert_that(_files(root)).is_equal_to(before)


def test_no_manifest_rewrite_turns_reconcile_into_action(offline: Offline) -> None:
    """Automation that cannot publish the manifest reports the needed edit."""
    tree = {key: value for key, value in BEFORE.items() if "beta" not in key}
    tree["moved/beta/SKILL.md"] = skill("beta", "beta body")
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: tree}, consumer_document(skills=["alpha", "beta"])
    )
    before = _files(root)
    report = repin_vendor(
        root=root, vendor_id="example", revision=NEW_SHA, rewrite_manifest=False
    )
    assert_that(report.status).is_equal_to("failed")
    assert_that("\n".join(report.action_required)).contains(
        "Manifest edit required", "moved/beta", "--baseline-ref"
    )
    assert_that(_files(root)).is_equal_to(before)


def test_pin_write_quotes_parser_divergent_sha(offline: Offline) -> None:
    """The writer quotes a SHA read differently by YAML 1.1 and YAML 1.2."""
    root = offline({OLD_SHA: BEFORE, NUMERIC_SHA: BEFORE}, consumer_document())
    report = repin_vendor(root=root, vendor_id="example", revision=NUMERIC_SHA)
    assert_that(report.status).is_equal_to("updated")
    text = (root / "ai-skills.yaml").read_text(encoding="utf-8")
    assert_that(text).contains(f'sha: "{NUMERIC_SHA}"')
    assert_that(yaml.safe_load(text)["vendors"][0]["sha"]).is_equal_to(NUMERIC_SHA)
    assert_that(_vendor(root)["sha"]).is_equal_to(NUMERIC_SHA)


@pytest.mark.parametrize("quoted", [False, True], ids=["plain", "quoted"])
def test_divergent_sha_controls_plain_rejected_quoted_valid(
    offline: Offline, quoted: bool
) -> None:
    """A plain divergent SHA fails before any write; the quoted spelling works."""
    root = offline({OLD_SHA: BEFORE, NUMERIC_SHA: BEFORE}, consumer_document())
    manifest = root / "ai-skills.yaml"
    spelling = f'"{NUMERIC_SHA}"' if quoted else NUMERIC_SHA
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(
            f"sha: {OLD_SHA}", f"sha: {spelling}"
        ),
        encoding="utf-8",
    )
    before = _files(root)
    if quoted:
        report = repin_vendor(root=root, vendor_id="example", keep_sha=True)
        assert_that(report.status).is_equal_to("unchanged")
        assert_that(_files(root)).is_equal_to(before)
        return
    with pytest.raises(ValueError, match="unquoted sha") as error:
        repin_vendor(root=root, vendor_id="example", keep_sha=True)
    assert_that(str(error.value)).contains(f'sha: "{NUMERIC_SHA}"')
    assert_that(_files(root)).is_equal_to(before)


def test_failure_after_publication_restores_every_file(
    offline: Offline, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A late compatibility failure restores manifest, lock and generated data."""
    root = offline({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document())
    before = _files(root)
    real = vendor_indexes.bake

    def failing_bake(*, repo_root: Path) -> None:
        real(repo_root=repo_root)
        raise RuntimeError("injected compatibility failure")

    monkeypatch.setattr(vendor_indexes, "bake", failing_bake)
    with pytest.raises(RuntimeError, match="injected"):
        repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(_files(root)).is_equal_to(before)


def _git(root: Path, *args: str) -> str:
    """Run git with an isolated configuration.

    Args:
        root: Repository.
        *args: Git arguments.

    Returns:
        Standard output.
    """
    git = shutil.which("git")
    assert_that(git).described_as("git executable on PATH").is_not_none()
    return subprocess.run(  # nosec B603 - resolved local git, fixed argv
        [
            str(git),
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.invalid",
            "-c",
            "commit.gpgsign=false",
            *args,
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
        env={
            "PATH": os.environ.get("PATH", os.defpath),
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_CONFIG_NOSYSTEM": "1",
        },
    ).stdout


@pytest.mark.parametrize("in_base", [False, True])
def test_baseline_lineage_present_on_only_one_side(
    offline: Offline, monkeypatch: pytest.MonkeyPatch, in_base: bool
) -> None:
    """A missing index stays missing on its own side of the comparison."""
    root = offline({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document())
    index = root / "ai-skills.lineage.json"
    content = b"[]\r\n"
    if in_base:
        index.write_bytes(content)
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    if in_base:
        index.unlink()
    else:
        index.write_bytes(content)
    observed = []
    observe = catalog.observe

    def capture(**kwargs: Any) -> Any:
        """Record the index visible to each real catalog load."""
        observed.append(index.read_bytes() if index.exists() else None)
        return observe(**kwargs)

    monkeypatch.setattr(catalog, "observe", capture)
    report = repin_vendor(
        root=root,
        vendor_id="example",
        revision=NEW_SHA,
        baseline=repin_cli.baseline_at_ref(repo_root=root, git_ref="HEAD"),
    )
    assert_that(report.failed).is_false()
    working = None if in_base else content
    assert_that(observed).is_equal_to([content if in_base else None, working])
    assert_that(index.read_bytes() if index.exists() else None).is_equal_to(working)


def test_cli_keep_sha_baseline_ref_summarizes_base_branch(
    offline: Offline, capsys: pytest.CaptureFixture[str]
) -> None:
    """Renovate-style runs diff against the base branch's manifest and lock."""
    root = offline({OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document())
    _git(root, "init", "-q")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "base")
    manifest = root / "ai-skills.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace(OLD_SHA, NEW_SHA),
        encoding="utf-8",
    )
    renovated = manifest.read_bytes()
    summary = root.parent / "summary.md"
    status = cli.main(
        [
            "--repo-root",
            str(root),
            "repin",
            "--all",
            "--keep-sha",
            "--no-manifest-rewrite",
            "--baseline-ref",
            "HEAD",
            "--summary-path",
            str(summary),
        ]
    )
    assert_that(status).described_as(capsys.readouterr().err).is_zero()
    body = summary.read_text(encoding="utf-8")
    assert_that(body).contains(
        f"`{OLD_SHA}` → `{NEW_SHA}`",
        f"compare/{OLD_SHA}...{NEW_SHA}",
        marker(vendor="example", revision=NEW_SHA),
    )
    assert_that(
        [item.sha for item in read_lock(root / "ai-skills.lock").vendors]
    ).is_equal_to([NEW_SHA])
    changed = _git(root, "status", "--porcelain").split()
    assert_that(changed).contains("ai-skills.lock", "ai-skills.yaml")
    # The CI path never rewrites the Renovate-edited manifest.
    assert_that(manifest.read_bytes()).is_equal_to(renovated)


def test_cli_json_failure_exits_one_with_action_required(
    offline: Offline, capsys: pytest.CaptureFixture[str]
) -> None:
    """``--json`` stays parseable and a failed re-pin exits 1 with a body."""
    root = offline(
        {OLD_SHA: BEFORE, NEW_SHA: AFTER}, consumer_document(skills=["alpha", "beta"])
    )
    summary = root.parent / "body.md"
    capsys.readouterr()
    status = cli.main(
        [
            "--repo-root",
            str(root),
            "repin",
            "--vendor",
            "example",
            "--revision",
            NEW_SHA,
            "--json",
            "--summary-path",
            str(summary),
        ]
    )
    captured = capsys.readouterr()
    assert_that(status).is_equal_to(1)
    payload = json.loads(captured.out)
    assert_that(payload["status"]).is_equal_to("failed")
    assert_that(payload["actionRequired"]).is_not_empty()
    assert_that(summary.read_text(encoding="utf-8")).contains("### Action required")
    assert_that(captured.err).contains("repin: example: Dead selector")


def test_cli_rejects_unknown_vendor_and_bad_revision(
    offline: Offline, capsys: pytest.CaptureFixture[str]
) -> None:
    """Selection errors fail before any write with a clear message."""
    root = offline({OLD_SHA: BEFORE}, consumer_document())
    args = ["--repo-root", str(root), "repin"]
    assert_that(
        cli.main([*args, "--vendor", "missing", "--revision", NEW_SHA])
    ).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("Unknown vendor id: missing")
    assert_that(
        cli.main([*args, "--vendor", "example", "--revision", "HEAD"])
    ).is_equal_to(1)
    assert_that(capsys.readouterr().out).contains("Revision must be a lowercase")
    assert_that(repin_cli.list_vendor_ids(repo_root=root)).is_equal_to(("example",))


def _upstream_manifest(*, name: str, migrations: list[dict[str, str]]) -> str:
    """Render a vendor's own manifest publishing one skill.

    Args:
        name: Capability ID and directory name.
        migrations: Publisher-local identity migrations.

    Returns:
        Manifest YAML.
    """
    document: dict[str, Any] = {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": {"id": "upstream", "repo": "owner/example"},
        "packages": [
            {
                "id": "kit",
                "capabilities": [{"id": name, "path": f"skills/{name}"}],
            }
        ],
        "exports": ["kit"],
    }
    if migrations:
        document["overrides"] = {"migrations": migrations}
    return yaml.safe_dump(document, sort_keys=False)


def test_upstream_declared_rename_rewrites_consumer_selectors(offline: Offline) -> None:
    """A publisher-local migration in the upstream manifest renames selectors."""
    migration = {"from": "upstream/kit:skill/old", "to": "upstream/kit:skill/new"}
    trees = {
        OLD_SHA: {
            "ai-skills.yaml": _upstream_manifest(name="old", migrations=[]),
            "skills/old/SKILL.md": skill("old", "kit body"),
            "LICENSE": "MIT\n",
        },
        NEW_SHA: {
            "ai-skills.yaml": _upstream_manifest(name="new", migrations=[migration]),
            "skills/new/SKILL.md": skill("new", "kit body"),
            "LICENSE": "MIT\n",
        },
    }
    document = consumer_document(include=["upstream/kit:skill/old"])
    document["vendors"][0].pop("mapping")
    document["exports"] = ["git-pr"]
    root = offline(trees, document, legacy=False)
    report = repin_vendor(root=root, vendor_id="example", revision=NEW_SHA)
    assert_that(report.action_required).is_empty()
    assert_that(_vendor(root)["include"]).is_equal_to(["upstream/kit:skill/new"])
    assert_that(report.capabilities).contains(
        Change(
            subject="upstream/kit:skill/old",
            kind="renamed",
            detail="upstream/kit:skill/new (upstream)",
        )
    )
    assert_that(report.unapplied_moves).is_empty()
