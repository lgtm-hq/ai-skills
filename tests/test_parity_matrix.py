"""Matrix qualification and refresh tests with an injected observation date."""

import json
import shutil
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that

from ai_skills_engine.parity.build import (
    PARITY,
    adapter_digest,
    check_raw,
    compile_matrix,
)
from ai_skills_engine.parity.cli import main
from ai_skills_engine.parity.contract import deadline, validate
from ai_skills_engine.parity.runtime import effective_state
from ai_skills_engine.parity.versions import interval

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 1)
SOURCE = "evidence/codex/instruction-user-user-explode.yaml"


def _write(path: Path, data: object) -> None:
    """Write a private YAML fixture with a stable key order."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


@pytest.fixture
def tree(tmp_path: Path) -> Path:
    """Keep two real, unrelated routes to test selective rechecks.

    Args:
        tmp_path: Isolated checkout.

    Returns:
        Checkout containing evidence and adapter sources.
    """
    for folder in ("npm/ai-skills/lib", "src/ai_skills_engine/install"):
        shutil.copytree(ROOT / folder, tmp_path / folder)
    matrix = yaml.safe_load((ROOT / PARITY / "matrix.yaml").read_bytes())
    paths = [SOURCE, "evidence/cursor/ide/none/skill-project-repo-materialize.yaml"]
    matrix["cells"] = [c for c in matrix["cells"] if c["evidence"] in paths]
    # This fixture starts current so one deliberate change isolates a single host.
    for cell in matrix["cells"]:
        cell["adapterDigest"] = adapter_digest(tmp_path, cell["host"])
    for path in paths:
        _write(
            tmp_path / PARITY / path,
            yaml.safe_load((ROOT / PARITY / path).read_bytes()),
        )
    _write(tmp_path / PARITY / "matrix.yaml", matrix)
    return tmp_path


def test_all_spike_records_validate_unchanged() -> None:
    """Archival partial records may be read even when they cannot qualify."""
    for path in (ROOT / PARITY / "evidence").rglob("*.yaml"):
        validate(yaml.safe_load(path.read_bytes()), "record")


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"state": "partial"}, "lostFields"),
        ({"state": "policy-blocked"}, "policyMarkers"),
        ({"observed": "discovered"}, "invoked"),
        ({"lostFields": ["activation"]}, "lostFields"),
        ({"version": "0.165.0"}, "mismatch"),
        ({"mode": "native-plugin"}, "mismatch"),
        ({"os": "darwin-arm64"}, "mismatch"),
        ({"steps": []}, "steps"),
        ({"steps": [{"phase": "deploy"}]}, "steps"),
        ({"checkedOn": "2026-02-31"}, "day"),
        ({"recheckBy": "2026-11-01"}, "window"),
        ({"recheckBy": "2027-05-02"}, "window"),
        ({"state": "unverified", "notes": "unknown"}, "reason"),
    ],
)
def test_invalid_claim(
    tree: Path, change: dict[str, Any], error: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Refuse invalid evidence through the same command CI uses."""
    path = tree / PARITY / SOURCE
    _write(path, {**yaml.safe_load(path.read_bytes()), **change})
    assert_that(main(["validate", "--repo-root", str(tree)], today=TODAY)).is_equal_to(
        1
    )
    assert_that(capsys.readouterr().err).contains(error)


@pytest.mark.parametrize("tier", ["verified", "community"])
@pytest.mark.parametrize(
    "evidence", ["docs", "evidence/missing.yaml", "../outside.yaml"]
)
def test_claims_require_real_records(tree: Path, tier: str, evidence: str) -> None:
    """Qualified tiers cannot fall back to prose or escape the evidence root."""
    path = tree / PARITY / "matrix.yaml"
    data = yaml.safe_load(path.read_bytes())
    data["cells"][0].update(tier=tier, evidence=evidence)
    _write(path, data)
    with pytest.raises((ValueError, FileNotFoundError)):
        compile_matrix(tree)


@pytest.mark.parametrize(
    ("selector", "error"),
    [
        (">=0.164 <0.165", "duplicate"),
        ("*", "overlap"),
        ("<=0.164", "overlap"),
        (">2 <1", "empty"),
        ("bad", "invalid"),
    ],
)
def test_invalid_ranges(tree: Path, selector: str, error: str) -> None:
    """Check boundaries even for a second cell without evidence."""
    path = tree / PARITY / "matrix.yaml"
    data = yaml.safe_load(path.read_bytes())
    data["cells"].append(
        {
            **data["cells"][0],
            "versions": selector,
            "tier": "unverified",
            "evidence": "docs",
        }
    )
    _write(path, data)
    with pytest.raises(ValueError, match=error):
        compile_matrix(tree)


def test_adjacent_ranges_and_calendar_end() -> None:
    """Ranges touching at an excluded boundary are disjoint."""
    assert_that(interval(">=2.0 <3").overlaps(interval(">=3"))).is_false()
    assert_that(interval("<=2.0.0").overlaps(interval(">2"))).is_false()
    assert_that(deadline(date(2023, 8, 31))).is_equal_to(date(2024, 2, 29))


def test_selective_due_and_required_expiration(
    tree: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Deadline is inclusive and due lists remain usable on a red CI gate."""
    args = ["--repo-root", str(tree)]
    last = date(2027, 2, 1)
    expired = date(2027, 2, 2)
    assert_that(main(["validate", *args], today=last)).is_zero()
    assert_that(main(["validate", *args], today=expired)).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains("codex", "expired")
    assert_that(main(["due", *args], today=expired)).is_zero()
    assert_that(capsys.readouterr().out).contains("codex", "expired").does_not_contain(
        "cursor"
    )
    path = tree / PARITY / "matrix.yaml"
    data = yaml.safe_load(path.read_bytes())
    data["cells"][0]["required"] = False
    _write(path, data)
    assert_that(main(["validate", *args], today=expired)).is_zero()


def test_required_adapter_missing(tree: Path) -> None:
    """A missing mandatory adapter is a gate failure even before expiry."""
    path = tree / PARITY / SOURCE
    _write(
        path,
        {
            **yaml.safe_load(path.read_bytes()),
            "state": "adapter-missing",
            "observed": "absent",
        },
    )
    assert_that(main(["validate", "--repo-root", str(tree)], today=TODAY)).is_equal_to(
        1
    )


@pytest.mark.parametrize(
    "source",
    [
        "npm/ai-skills/lib/adapters/codex/roles.ts",
        "src/ai_skills_engine/install/codex/plugin.py",
    ],
)
def test_adapter_change_and_generation_drift(
    tree: Path, source: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """A source edit affects only its host and regeneration cannot renew it."""
    args = ["--repo-root", str(tree)]
    assert_that(main(["generate", *args], today=TODAY)).is_zero()
    assert_that(main(["generate", "--check", *args], today=TODAY)).is_zero()
    (tree / source).write_text("changed")
    assert_that(main(["generate", "--check", *args], today=TODAY)).is_equal_to(1)
    assert_that(capsys.readouterr().err).contains(
        "npm/ai-skills/data", "src/ai_skills_engine/data"
    )
    assert_that(main(["generate", *args], today=TODAY)).is_zero()
    assert_that(main(["due", *args], today=TODAY)).is_zero()
    assert_that(capsys.readouterr().out).contains("codex", "adapter").does_not_contain(
        "cursor"
    )
    matrix = compile_matrix(tree)
    cell = matrix["cells"][0]
    assert_that(
        effective_state(
            cell,
            today=TODAY,
            digest=matrix["adapterDigests"]["codex"],
            version="0.164.1",
        )
    ).is_equal_to("unverified")


@pytest.mark.parametrize("version", ["0.164.1", "0.165.0", "1.164.0"])
def test_report_drives_rechecks(
    tree: Path, version: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Changing only the patch number preserves current evidence."""
    path = tree / "report.json"
    record = yaml.safe_load((tree / PARITY / SOURCE).read_bytes())
    record.update(
        method="doctor-report/1",
        state="unverified",
        version=version,
        gatewayVersion="1",
        artifactDigest="sha256:" + "1" * 64,
    )
    path.write_text(json.dumps([record]))
    args = ["due", "--report", str(path), "--repo-root", str(tree)]
    assert_that(main(args, today=TODAY)).is_zero()
    output = capsys.readouterr().out
    if version == "0.164.1":
        assert_that(output).is_empty()
    else:
        assert_that(output).contains("version", "codex").does_not_contain("cursor")


@pytest.mark.parametrize("damage", ["edit", "delete", "extra", "duplicate"])
def test_raw_snapshot_integrity(tmp_path: Path, damage: str) -> None:
    """The index covers exactly the original files, including non-JSON probes."""
    raw = tmp_path / "cursor/raw"
    shutil.copytree(ROOT / PARITY / "evidence/cursor/raw", raw)
    check_raw(tmp_path)
    snapshot = next(raw.rglob("*.json"))
    if damage == "delete":
        snapshot.unlink()
    elif damage == "duplicate":
        index = raw / "INDEX.sha256"
        index.write_bytes(index.read_bytes() * 2)
    elif damage == "edit":
        snapshot.write_bytes(b"edited")
    else:
        (raw / "new.log").write_bytes(b"extra")
    with pytest.raises(ValueError, match="raw"):
        check_raw(tmp_path)


def test_derivation_cannot_extend_measurement(tree: Path) -> None:
    """A policy derivation never grants support after the personal expiry."""
    name = (
        "evidence/cursor/ide/local-plugin-import-disabled/"
        "skill-project-repo-materialize.yaml"
    )
    data = yaml.safe_load((ROOT / PARITY / "matrix.yaml").read_bytes())
    original = (
        tree / PARITY / "evidence/cursor/ide/none/skill-project-repo-materialize.yaml"
    )
    _write(
        original, {**yaml.safe_load(original.read_bytes()), "recheckBy": "2027-01-01"}
    )
    data["cells"] = [c for c in data["cells"] if c["evidence"] == name]
    _write(tree / PARITY / "matrix.yaml", data)
    _write(tree / PARITY / name, yaml.safe_load((ROOT / PARITY / name).read_bytes()))
    with pytest.raises(ValueError, match="derivation"):
        compile_matrix(tree)
