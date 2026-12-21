"""ADR 0012 section 3: vendor links outside the payload become pinned URLs."""

import json
import os
import shutil
from pathlib import Path
from typing import Any

import pytest
from artifact_helpers import bake_fixture, tar_files
from assertpy import assert_that

from ai_skills_engine.artifacts import link_summary
from ai_skills_engine.artifacts.upstream_links import (
    DeadReason,
    FileLinks,
    LinkKind,
    Upstream,
    classify,
    link_records,
    rewrite_upstream_links,
)
from ai_skills_engine.inventory.load import load_inventory
from ai_skills_engine.repin.index_diff import capabilities
from ai_skills_engine.selection.load import load_inputs

FIXTURE = Path(__file__).parent / "fixtures/upstream-links"
# Regenerate the expected delivered bytes from a real build (never by hand):
# AI_SKILLS_UPDATE_LINK_GOLDENS=1 pytest tests/test_upstream_links.py -k golden
UPDATE_GOLDENS = os.environ.get("AI_SKILLS_UPDATE_LINK_GOLDENS") == "1"
SHA = "0123456789abcdef0123456789abcdef01234567"
BLOB = f"https://github.com/owner/example/blob/{SHA}"
DELIVERED = "packages/example/tools/skill/linker/SKILL.md"


@pytest.fixture
def linked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Copy the consumer and vendor fixture trees and forbid network use.

    Args:
        tmp_path: Isolated directory.
        monkeypatch: Network guard.

    Returns:
        Directory holding ``consumer`` and ``vendor``.
    """

    def forbidden(*_args: object, **_kwargs: object) -> None:
        """Reject network acquisition; the vendor snapshot is supplied."""
        pytest.fail("Link rewrite tests must remain offline")

    monkeypatch.setattr("socket.socket.connect", forbidden)
    root = tmp_path / "fixture"
    shutil.copytree(src=FIXTURE, dst=root)
    return root


def _build(root: Path, name: str = "out") -> Path:
    """Build every artifact of the fixture consumer.

    Args:
        root: Fixture directory.
        name: Output directory name.

    Returns:
        Artifact directory.
    """
    destination = root / name
    bake_fixture(
        root=root / "consumer",
        destination=destination,
        roots={"example": root / "vendor"},
    )
    return destination


def _delivered(output: Path) -> tuple[str, dict[str, Any], str]:
    """Read the delivered skill, its index record and the package notice.

    Args:
        output: Artifact directory.

    Returns:
        Delivered SKILL.md text, capability index record and NOTICE.md text.
    """
    files = tar_files(output / "example--tools.tar")
    index = json.loads(files["index.json"][0])
    record = capabilities(index)["example/tools:skill/linker"]
    return (
        files[DELIVERED][0].decode(),
        record,
        files["NOTICE.md"][0].decode(),
    )


def test_golden_delivered_skill_and_link_record(linked: Path) -> None:
    """The delivered bytes and the index link record match the goldens."""
    text, record, _notice = _delivered(_build(linked))
    outputs = {
        "SKILL.md": text,
        "links.json": json.dumps(record["links"], indent=2, sort_keys=True) + "\n",
    }
    for name, value in outputs.items():
        golden = FIXTURE / "expected" / name
        if UPDATE_GOLDENS:
            golden.parent.mkdir(exist_ok=True)
            golden.write_text(value, encoding="utf-8")
        assert_that(value).described_as(name).is_equal_to(
            golden.read_text(encoding="utf-8")
        )


@pytest.mark.parametrize(
    ("source", "delivered"),
    [
        pytest.param(
            "[guide](../../docs/guide.md)",
            f"[guide](<{BLOB}/docs/guide.md>)",
            id="file-to-blob",
        ),
        pytest.param(
            "[docs](../../docs/)",
            f"[docs](<https://github.com/owner/example/tree/{SHA}/docs>)",
            id="folder-to-tree",
        ),
        pytest.param(
            "![logo](../../assets/logo.png)",
            "![logo](<https://raw.githubusercontent.com/owner/example/"
            f"{SHA}/assets/logo.png>)",
            id="image-to-raw",
        ),
        pytest.param(
            "[usage](../../docs/guide.md#usage)",
            f"[usage](<{BLOB}/docs/guide.md#usage>)",
            id="fragment-kept",
        ),
        pytest.param(
            "[readme](/README.md)",
            f"[readme](<{BLOB}/README.md>)",
            id="leading-slash-from-repository-root",
        ),
        pytest.param(
            "[spaced](<../../docs/my file.md>)",
            f"[spaced](<{BLOB}/docs/my%20file.md>)",
            id="percent-encoded-segments",
        ),
        pytest.param(
            "[guide-ref]: ../../docs/guide.md#reference",
            f"[guide-ref]: <{BLOB}/docs/guide.md#reference>",
            id="reference-definition",
        ),
        pytest.param("[notes](notes.md)", "[notes](notes.md)", id="inside-payload"),
    ],
)
def test_vendor_destination_forms(linked: Path, source: str, delivered: str) -> None:
    """Each destination form follows the rule; payload links stay as written."""
    original = (linked / "vendor/skills/linker/SKILL.md").read_text(encoding="utf-8")
    text, _record, _notice = _delivered(_build(linked))
    assert_that(original).contains(source)
    assert_that(text).contains(delivered)


def test_root_relative_payload_link_stays_local(
    linked: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inventory and relocation must never resolve a vendor link on the host (#761)."""
    skill = linked / "vendor/skills/linker/SKILL.md"
    target = "/skills/linker/notes.md"
    skill.write_text(
        skill.read_text(encoding="utf-8") + f"\n[local]({target}?view=1#notes)\n",
        encoding="utf-8",
    )
    resolve = Path.resolve

    def guarded(path: Path, strict: bool = False) -> Path:
        """Fail before any host-root lookup of the fixture destination."""
        if path == Path(target):
            pytest.fail(f"Host-root lookup: {path}")
        return resolve(path, strict=strict)

    monkeypatch.setattr(Path, "resolve", guarded)
    text, record, _notice = _delivered(_build(linked))
    assert_that(text).contains("[local](<notes.md?view=1#notes>)")
    assert_that(record["portability"]).is_empty()
    assert_that(json.dumps(record["links"])).contains(target)


def test_code_spans_and_fences_are_untouched(linked: Path) -> None:
    """Destination-like text in code is not a destination and keeps its bytes."""
    text, _record, _notice = _delivered(_build(linked))
    assert_that(text).contains("Code span: `[guide](../../docs/guide.md)`")
    assert_that(text).contains("```md\n[guide](../../docs/guide.md)\n```")


def test_host_variable_is_untouched_and_unreported(linked: Path) -> None:
    """Safe host variables are left for expansion and stay out of reports."""
    text, record, _notice = _delivered(_build(linked))
    inventory = load_inventory(
        linked / "consumer", vendor_roots={"example": linked / "vendor"}
    )
    reported = [item["original"] for item in link_records(_index(record))]
    assert_that(text).contains("[script](${CLAUDE_SKILL_DIR}/scripts/run.sh)")
    assert_that(" ".join(reported)).does_not_contain("CLAUDE_SKILL_DIR")
    assert_that(
        " ".join(item.message for item in inventory.diagnostics)
    ).does_not_contain("CLAUDE_SKILL_DIR")


@pytest.mark.parametrize(
    ("original", "target", "reason"),
    [
        pytest.param(
            "../../../outside.md", None, "outside-repository", id="above-root"
        ),
        pytest.param("../../docs/gone.md", "docs/gone.md", "missing", id="missing"),
    ],
)
def test_dead_links_are_untouched_and_reported(
    linked: Path, original: str, target: str | None, reason: str
) -> None:
    """Dead targets stay as written, are indexed, and lint as warnings only."""
    text, record, _notice = _delivered(_build(linked))
    inventory = load_inventory(
        linked / "consumer", vendor_roots={"example": linked / "vendor"}
    )
    dead = [
        item
        for item in inventory.diagnostics
        if item.code == "inventory.dead-upstream-link" and original in item.message
    ]
    assert_that(text).contains(f"]({original})")
    assert_that(record["links"][0]["dead"]).contains(
        {"original": original, "target": target, "reason": reason}
    )
    assert_that(dead).is_length(1)
    assert_that(dead[0].warning).is_true()
    assert_that([item.code for item in inventory.diagnostics]).does_not_contain(
        "inventory.undeclared-resource"
    )


def test_first_party_link_outside_payload_still_fails(linked: Path) -> None:
    """First-party content keeps the strict rule even when the target exists."""
    skill = linked / "consumer/skills/local/SKILL.md"
    (linked / "consumer/outside.md").write_text("Outside.\n", encoding="utf-8")
    skill.write_text(
        skill.read_text(encoding="utf-8") + "\n[outside](../../outside.md)\n",
        encoding="utf-8",
    )
    _inventory, selection = load_inputs(
        linked / "consumer", vendor_roots={"example": linked / "vendor"}
    )
    assert_that(selection.valid).is_false()
    assert_that([item.code for item in selection.diagnostics]).contains(
        "inventory.undeclared-resource"
    )


def test_output_is_byte_identical_across_runs(linked: Path) -> None:
    """Two builds of the same inputs produce identical artifacts."""
    first, second = _build(linked, "first"), _build(linked, "second")
    names = sorted(path.name for path in first.iterdir())
    assert_that(names).is_equal_to(sorted(path.name for path in second.iterdir()))
    for name in names:
        assert_that((first / name).read_bytes()).described_as(name).is_equal_to(
            (second / name).read_bytes()
        )


def test_notice_names_the_modified_origin(linked: Path) -> None:
    """The package notice has one line for the origin whose links changed."""
    _text, _record, notice = _delivered(_build(linked))
    assert_that(notice).contains(
        "## Modified files\n\n- `github.com/owner/example`: link destinations"
    )
    assert_that(notice).does_not_contain("`github.com/fixture/consumer`: link")


def test_local_relocation_alone_marks_vendor_modified(linked: Path) -> None:
    """A local edit alone must appear in both the index and notice."""
    skill = linked / "vendor/skills/linker/SKILL.md"
    skill.write_text(
        "---\nname: linker\ndescription: Plain.\n---\n\n"
        "[notes](/skills/linker/notes.md)\n",
        encoding="utf-8",
    )
    text, record, notice = _delivered(_build(linked))
    assert_that(text).contains("[notes](<notes.md>)")
    (file,) = record["links"]
    assert_that(file["file"]).is_equal_to("SKILL.md")
    (rewrite,) = file["rewritten"]
    assert_that(rewrite).contains_entry(kind="local", result="notes.md")
    assert_that(notice).contains("## Modified files\n\n- `github.com/owner/example`")


def test_refused_local_html_relocation_is_reported(linked: Path) -> None:
    """An unquoted query cannot be safely relocated."""
    skill = linked / "vendor/skills/linker/SKILL.md"
    html = "<a href=/skills/linker/notes.md?a=1>notes</a>"
    skill.write_text(
        f"---\nname: linker\ndescription: Plain.\n---\n\n{html}\n", encoding="utf-8"
    )
    text, record, notice = _delivered(_build(linked))
    assert_that(text).contains(html)
    (dead,) = record["links"][0]["dead"]
    assert_that(dead).contains_entry(
        reason="unrewritable", cause="tag is not HTML to CommonMark and renders as text"
    )
    assert_that(notice).does_not_contain("Modified files")


def test_vendor_without_outside_links_is_unchanged(linked: Path) -> None:
    """A capability with no outside link gets no record and no notice line."""
    skill = linked / "vendor/skills/linker/SKILL.md"
    skill.write_text(
        "---\nname: linker\ndescription: Plain.\n---\n\n[notes](notes.md)\n",
        encoding="utf-8",
    )
    _text, record, notice = _delivered(_build(linked))
    assert_that(record).does_not_contain_key("links")
    assert_that(notice).does_not_contain("Modified files")


def test_link_summary_lists_counts_and_links(linked: Path) -> None:
    """The CI summary shows both sections with counts and every link."""
    summary = link_summary.render(_build(linked) / "index.json")
    assert_that(summary).starts_with("## Vendor links (ADR 0012)\n")
    assert_that(summary).contains("### Rewritten links\n\nCount: 7\n")
    assert_that(summary).contains("### Dead upstream links\n\nCount: 2\n")
    assert_that(summary).contains(
        "- `example/tools:skill/linker` `SKILL.md`: `../../docs/gone.md` (missing)"
    )


def test_blockquote_link_is_rewritten_and_portable(linked: Path) -> None:
    """A blockquote-continued vendor link is rewritten without portability loss."""
    skill = linked / "vendor/skills/linker/SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8")
        + "\n> Quoted [guide](\n> ../../docs/guide.md#quoted).\n",
        encoding="utf-8",
    )
    text, record, _notice = _delivered(_build(linked))
    assert_that(text).contains(f"> <{BLOB}/docs/guide.md#quoted>).")
    assert_that(record["portability"]).is_empty()
    assert_that(
        [item["original"] for item in record["links"][0]["rewritten"]]
    ).contains("../../docs/guide.md#quoted")


def test_html_and_scheme_destinations_warn_in_inventory(linked: Path) -> None:
    """Inventory warns for a dead HTML link and a ``tel:`` link, never errors."""
    skill = linked / "vendor/skills/linker/SKILL.md"
    skill.write_text(
        skill.read_text(encoding="utf-8")
        + '\n<a href="../../docs/nope.md">nope</a> [call](tel:+15555550100)\n',
        encoding="utf-8",
    )
    inventory = load_inventory(
        linked / "consumer", vendor_roots={"example": linked / "vendor"}
    )
    messages = [
        item.message
        for item in inventory.diagnostics
        if item.code == "inventory.dead-upstream-link"
    ]
    assert_that(" ".join(messages)).contains("../../docs/nope.md: missing")
    assert_that(" ".join(messages)).contains("tel:+15555550100: other-scheme")
    assert_that([item.code for item in inventory.diagnostics]).does_not_contain(
        "inventory.undeclared-resource"
    )
    _text, record, _notice = _delivered(_build(linked))
    dead = {item["original"]: item["reason"] for item in record["links"][0]["dead"]}
    assert_that(dead).contains_entry({"../../docs/nope.md": "missing"})
    assert_that(dead).contains_entry({"tel:+15555550100": "other-scheme"})


def test_unsupported_origin_reports_no_permalink(tmp_path: Path) -> None:
    """A non-GitHub origin cannot be linked, so the destination is reported."""
    (tmp_path / "skills/a").mkdir(parents=True)
    (tmp_path / "docs.md").write_text("Docs.\n", encoding="utf-8")
    upstream = Upstream(root=tmp_path, origin="gitlab.com/owner/example", sha=SHA)
    outcome = classify(
        "../../docs.md",
        source_file=tmp_path / "skills/a/SKILL.md",
        upstream=upstream,
        image=False,
    )
    assert_that(outcome).is_not_none()
    assert_that(outcome.reason if outcome else None).is_equal_to(
        DeadReason.NO_PERMALINK
    )


@pytest.mark.parametrize(
    "raw", ["javascript:alert(1)", "javascript:alert(1)//${a}", "file:///x${a}"]
)
def test_unsafe_scheme_still_raises(tmp_path: Path, raw: str) -> None:
    """Unsafe schemes are rejected before any rewrite decision."""
    upstream = Upstream(root=tmp_path, origin="github.com/owner/example", sha=SHA)
    with pytest.raises(ValueError, match="path escape rejected"):
        classify(
            raw,
            source_file=tmp_path / "SKILL.md",
            upstream=upstream,
            image=False,
        )


def test_moved_target_resolver_extension_point(tmp_path: Path) -> None:
    """A resolver may follow a missing target to a file present at the pin."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/new.md").write_text("New.\n", encoding="utf-8")
    upstream = Upstream(
        root=tmp_path,
        origin="github.com/owner/example",
        sha=SHA,
        moved={"docs/old.md": "docs/new.md"}.get,
    )
    text, outcomes = rewrite_upstream_links(
        text="[old](docs/old.md)\n",
        source_file=tmp_path / "README.md",
        upstream=upstream,
        inside=lambda _raw: None,
    )
    assert_that(text).is_equal_to(f"[old](<{BLOB}/docs/new.md>)\n")
    assert_that(outcomes[0].kind).is_equal_to(LinkKind.BLOB)
    assert_that(outcomes[0].target).is_equal_to("docs/new.md")


@pytest.mark.parametrize(
    ("raw", "reason"),
    [
        pytest.param("../Docs/Guide.md", "missing", id="case-differs"),
        pytest.param("../docs/guide.md/", "missing", id="file-as-folder"),
    ],
)
def test_existence_is_exact(tmp_path: Path, raw: str, reason: str) -> None:
    """Names match byte for byte, whatever the host filesystem's case rules."""
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/guide.md").write_text("Guide.\n", encoding="utf-8")
    (tmp_path / "skill").mkdir()
    upstream = Upstream(root=tmp_path, origin="github.com/owner/example", sha=SHA)
    outcome = classify(
        raw, source_file=tmp_path / "skill/SKILL.md", upstream=upstream, image=False
    )
    assert_that(outcome.reason if outcome else None).is_equal_to(reason)


@pytest.mark.parametrize(
    "record",
    [
        pytest.param(
            {"file": "a.md", "sourceDigest": "sha256:0", "rewritten": [{}], "dead": []},
            id="missing-outcome-fields",
        ),
        pytest.param(
            {"file": "a.md", "sourceDigest": "sha256:0", "rewritten": [], "dead": [1]},
            id="outcome-not-a-mapping",
        ),
        pytest.param(
            {"file": "a.md", "sourceDigest": "sha256:0", "rewritten": []},
            id="missing-record-field",
        ),
    ],
)
def test_file_links_rejects_malformed_records(record: dict[str, Any]) -> None:
    """A malformed stored record fails with a clear message, never KeyError."""
    with pytest.raises((TypeError, ValueError), match="malformed link fields"):
        FileLinks.from_json(record)


def test_file_links_round_trip(linked: Path) -> None:
    """The serialized record parses back to the same outcomes."""
    _text, record, _notice = _delivered(_build(linked))
    parsed = FileLinks.from_json(record["links"][0])
    assert_that(parsed.to_json()).is_equal_to(record["links"][0])


def _index(record: dict[str, Any]) -> dict[str, Any]:
    """Wrap one capability record as a minimal index.

    Args:
        record: Capability record.

    Returns:
        Index-shaped mapping.
    """
    return {"packages": [{"capabilities": [record]}]}
