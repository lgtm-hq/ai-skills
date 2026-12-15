"""Lock and re-pin the same symlinked vendor through both acquisition paths."""

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that
from repin_helpers import (
    BEFORE,
    NEW_SHA,
    OLD_SHA,
    consumer_document,
    write_consumer,
    write_tree,
)

from ai_skills_engine import cli
from ai_skills_engine.bake import vendor_plugins
from ai_skills_engine.lockfile import read_lock
from ai_skills_engine.registry.vendor_links import materialize_file_links
from ai_skills_engine.repin.run import vendor_record


@pytest.fixture
def symlink_vendor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Model the documentation alias in mattpocock/skills (#669).

    Args:
        tmp_path: Isolated test directory.
        monkeypatch: Redirect the source cache away from the user's pins.

    Returns:
        Vendor checkout with an internal documentation link.
    """
    monkeypatch.setenv("AI_SKILLS_CACHE", str(tmp_path / "cache"))
    vendor = tmp_path / "vendor"
    write_tree(dest=vendor, tree={**BEFORE, "CLAUDE.md": "Vendor instructions.\n"})
    (vendor / "AGENTS.md").symlink_to("CLAUDE.md")
    return vendor


def _require_instructions(document: dict[str, Any]) -> None:
    """Make a selected skill require the file exposed through the alias.

    Args:
        document: Consumer manifest to update.
    """
    package = document["vendors"][0]["mapping"]["packages"][0]
    package["extraFiles"] = ["AGENTS.md"]
    package["capabilities"] = {
        "alpha": {"resources": ["example/tools:resource/agents"]}
    }


@pytest.mark.parametrize("fetch", [False, True], ids=["snapshot", "archive"])
@pytest.mark.parametrize("case", ["internal", "outside", "cycle", "dangling"])
def test_lock_and_repin_symlink_vendor(
    symlink_vendor: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fetch: bool,
    case: str,
) -> None:
    """Exercise acquisition, cached baseline and actual SHA movement (#669)."""
    vendor = symlink_vendor
    link = vendor / "AGENTS.md"
    if case != "internal":
        link.unlink()
        if case == "outside":
            (tmp_path / "outside.md").write_text("Private.\n")
            link.symlink_to("../outside.md")
        elif case == "cycle":
            link.symlink_to("second.md")
            (vendor / "second.md").symlink_to("AGENTS.md")
            (vendor / "third.md").symlink_to("second.md")
        else:
            link.symlink_to("absent.md")
    original = link.readlink()
    root = tmp_path / "consumer"
    document = consumer_document()
    if case == "internal":
        # Require the alias itself so silently ignoring the link cannot pass.
        _require_instructions(document)
    write_consumer(root=root, document=document)
    supplied = ["--vendor-root", f"example={vendor}"]
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz", compresslevel=0) as tar:
        tar.add(vendor, arcname="repo-sha")
    monkeypatch.setattr(
        vendor_plugins, "_http_get_bytes", lambda **_: archive.getvalue()
    )
    if fetch:
        supplied = []
    args = ["--repo-root", str(root)]
    for command, sha in (
        (["lock"], OLD_SHA),
        (["repin", "--vendor", "example", "--revision", NEW_SHA, "--json"], NEW_SHA),
    ):
        status = cli.main([*args, *command, *supplied])
        output = capsys.readouterr()
        assert_that(status).described_as(output.err).is_zero()
        assert_that(read_lock(root / "ai-skills.lock").vendors[0].sha).is_equal_to(sha)
        if case != "internal":
            assert_that(output.err).contains("warning", "AGENTS.md", "skipping")
        if sha == NEW_SHA:
            assert_that(json.loads(output.out)["status"]).is_equal_to("updated")
        assert_that(link.readlink()).is_equal_to(original)
    # A second machine fetching the locked SHA must reproduce an offline
    # snapshot's digest, even for an archive that contains skipped links.
    monkeypatch.setenv("AI_SKILLS_CACHE", str(tmp_path / "cold"))
    assert_that(cli.main([*args, "lock", "--fetch"])).is_zero()
    assert_that(cli.main([*args, "lock", "--check"])).is_zero()
    assert_that(cli.main([*args, "validate", "--strict"])).is_zero()


def test_vendor_links_preserve_internal_bytes_and_skip_indirect_escapes(
    symlink_vendor: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Resolve chains before edits and never read through a directory alias."""
    root = symlink_vendor
    target = root / "CLAUDE.md"
    target.chmod(0o755)
    (root / "docs").mkdir()
    alias = root / "docs/instructions.md"
    alias.symlink_to("../AGENTS.md")
    outside = root.parent / "private.md"
    outside.write_bytes(b"private")
    (root / "external").symlink_to(outside)
    (root / "indirect").symlink_to("external")
    (root / "parent").symlink_to("..", target_is_directory=True)
    (root / "nested").symlink_to("parent/private.md")
    (root / "loop").symlink_to(".", target_is_directory=True)

    materialize_file_links(
        root=root,
        vendor=vendor_record(consumer_document()["vendors"][0]),
    )

    assert_that(alias.is_symlink()).is_false()
    assert_that(alias.read_bytes()).is_equal_to(target.read_bytes())
    assert_that(alias.stat().st_mode).is_equal_to(target.stat().st_mode)
    warnings = capsys.readouterr().err
    for name in ("external", "indirect", "parent", "nested", "loop"):
        assert_that((root / name).exists(follow_symlinks=False)).is_false()
        assert_that(warnings).contains(f"skipping symlink {name}")
    assert_that(outside.read_bytes()).is_equal_to(b"private")


def test_skipped_required_resource_cannot_be_published(
    symlink_vendor: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Skipping an escape must not silently shrink a required package (#669)."""
    root = tmp_path / "consumer"
    document = consumer_document()
    _require_instructions(document)
    write_consumer(root=root, document=document)
    args = ["--repo-root", str(root)]
    supplied = ["--vendor-root", f"example={symlink_vendor}"]
    link = symlink_vendor / "AGENTS.md"
    link.unlink()
    link.symlink_to("../outside.md")
    assert_that(cli.main([*args, "lock", *supplied])).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains(
        "skipping symlink", "selection.required-missing"
    )
    lock = root / "ai-skills.lock"
    assert_that(lock.exists()).is_false()

    link.unlink()
    link.symlink_to("CLAUDE.md")
    assert_that(cli.main([*args, "lock", *supplied])).is_zero()
    baseline = lock.read_bytes()
    link.unlink()
    link.symlink_to("../outside.md")
    command = ["repin", "--vendor", "example", "--revision", NEW_SHA]
    assert_that(cli.main([*args, *command, *supplied])).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("skipping symlink", "AGENTS.md")
    assert_that(lock.read_bytes()).is_equal_to(baseline)
