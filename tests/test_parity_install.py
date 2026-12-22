"""Install-plane parity enforcement and read-only reports against real receipts."""

import json
from datetime import date
from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from assertpy import assert_that
from install_helpers import GOLDEN, GOLDEN_DIGEST, profile_path, run

from ai_skills_engine import cli
from ai_skills_engine.parity import report, runtime
from ai_skills_engine.parity.contract import ENGINE, validate

pytest_plugins = ["install_helpers"]
INSTALL = ["install", "--global", "--artifacts", str(GOLDEN), "-y"]
STRICT = "apiVersion: ai-skills.dev/policy/v1\nprovenance: {strict: true}\n"


def _cursor(host: str) -> dict[str, str]:
    """Mock only the host identity, never the verification step."""
    return {
        "host": host,
        "interface": "ide",
        "version": "3.27.22",
        "os": "darwin-arm64",
        "policy": "none",
    }


@pytest.mark.parametrize("command", ["install", "update", "preview", "project"])
def test_strict_refuses_before_writes(
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: str,
) -> None:
    """The check includes receipt-only destinations on update and dry runs."""
    path = profile_path(consumer)
    args = [*INSTALL, "-a", "codex"]
    if command == "update":
        assert_that(run(capsys, *args)[0]).is_zero()
        args = ["update", "--global"]
    elif command == "preview":
        args.append("--dry-run")
    elif command == "project":
        args[1] = "--project"
    before = path.read_bytes() if path.exists() else None
    policy = consumer / "org.yaml"
    policy.write_text(STRICT)
    monkeypatch.setenv("AI_SKILLS_POLICY", str(policy))
    monkeypatch.setenv("PATH", "")
    status, _, error = run(capsys, *args)
    assert_that(status).is_equal_to(1)
    assert_that(error).contains(
        "policy-blocked", "codex/cli/unknown", "skill", "unverified"
    )
    assert_that(path.read_bytes() if path.exists() else None).is_equal_to(before)
    assert_that((consumer / ".codex").exists()).is_equal_to(command == "update")


@pytest.fixture
def current_cursor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate the exact adapter under test at the time of the Cursor probe."""
    matrix = json.loads((ENGINE / "data/parity.json").read_bytes())
    matrix["adapterDigests"]["cursor"] = next(
        cell["adapterDigest"] for cell in matrix["cells"] if cell["host"] == "cursor"
    )
    path = tmp_path / "data/parity.json"
    path.parent.mkdir()
    path.write_text(json.dumps(matrix))
    monkeypatch.setattr(runtime, "ENGINE", tmp_path)


@pytest.mark.usefixtures("current_cursor")
def test_only_current_supported_cells_authorize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Use an injected date so the positive control survives actual expiry."""
    monkeypatch.setattr(runtime, "product", _cursor)
    cell = next(
        c
        for c in json.loads((ENGINE / "data/parity.json").read_bytes())["cells"]
        if c["evidence"] == "evidence/cursor/ide/none/specialist-user-user-explode.yaml"
    )

    def state(on: date, version: str) -> str:
        """Evaluate the same record without a live installation."""
        return runtime.effective_state(
            cell, today=on, digest=cell["adapterDigest"], version=version
        )

    assert_that(state(date(2027, 5, 1), "3.27.99")).is_equal_to("supported")
    assert_that(state(date(2027, 5, 2), "3.27.99")).is_equal_to("unverified")
    assert_that(state(date(2027, 5, 1), "3.28.0")).is_equal_to("unverified")
    clock = Mock(wraps=date)
    clock.today.return_value = date(2027, 5, 1)
    monkeypatch.setattr(runtime, "date", clock)
    runtime.require_parity(
        host="cursor", roles={"specialist"}, mode="user-explode", scope="user"
    )
    with pytest.raises(ValueError, match="partial skill"):
        runtime.require_parity(
            host="cursor", roles={"skill"}, mode="user-explode", scope="user"
        )
    clock.today.return_value = date(2027, 5, 2)
    with pytest.raises(ValueError, match="unverified specialist"):
        runtime.require_parity(
            host="cursor", roles={"specialist"}, mode="user-explode", scope="user"
        )


@pytest.mark.parametrize(
    ("yes", "answer", "damage", "observed"),
    [
        (True, True, False, "discovered"),
        (False, False, False, "discovered"),
        (False, True, False, "invoked"),
        (False, True, True, "absent"),
    ],
)
def test_doctor_verifies_before_asking(
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    yes: bool,
    answer: bool,
    damage: bool,
    observed: str,
) -> None:
    """No invocation is inferred from a cache, --yes or a damaged projection."""
    assert_that(run(capsys, *INSTALL, "-a", "cursor", "-a", "codex")[0]).is_zero()
    cache = consumer / ".ai-skills/doctor.json"
    cache.parent.mkdir(exist_ok=True)
    cache.write_bytes(b"untouched")
    before = profile_path(consumer).read_bytes()
    if damage:
        (consumer / ".cursor/skills/peer/SKILL.md").unlink()
    monkeypatch.setattr(report, "product", _cursor)
    prompts = []

    def confirm(*args: str) -> bool:
        """Record whether a human was consulted."""
        prompts.append(args)
        return answer

    monkeypatch.setattr(report, "_confirmed", confirm)
    args = ["doctor", "--report", "--host", "cursor"]
    assert_that(cli.main([*args, *(["--yes"] if yes else [])])).is_zero()
    records = yaml.safe_load(capsys.readouterr().out)
    validate(records, "report")
    assert_that(records).is_length(1)
    assert_that(records[0]["artifactDigest"]).is_equal_to(GOLDEN_DIGEST)
    assert_that(records[0]["observed"]).is_equal_to(observed)
    assert_that(records[0]["state"]).is_equal_to("unverified")
    assert_that(bool(prompts)).is_equal_to(not yes and not damage)
    assert_that(cache.read_bytes()).is_equal_to(b"untouched")
    assert_that(profile_path(consumer).read_bytes()).is_equal_to(before)


def test_missing_product_is_not_invented(
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing binary must never turn into a guessed version or a partial report."""
    assert_that(run(capsys, *INSTALL, "-a", "codex")[0]).is_zero()
    monkeypatch.setenv("PATH", "")
    assert_that(cli.main(["doctor", "--report", "--json"])).is_equal_to(1)
    captured = capsys.readouterr()
    assert_that(captured.out).is_empty()
    assert_that(captured.err).contains("codex version")


def test_damaged_directory_preserves_other_observations(
    consumer: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A regular file replacing an owned directory affects only its cell."""
    assert_that(run(capsys, *INSTALL, "-a", "cursor", "-a", "codex")[0]).is_zero()
    folder = consumer / ".codex/skills/peer"
    folder.rename(consumer / "backup")
    folder.write_bytes(b"damage")
    identities = {
        "cursor": _cursor("cursor"),
        "codex": {
            "host": "codex",
            "interface": "cli",
            "version": "0.164.0",
            "os": "linux-x86_64",
        },
    }
    monkeypatch.setattr(report, "product", identities.__getitem__)
    assert_that(cli.main(["doctor", "--report", "--json", "--yes"])).is_zero()
    records = json.loads(capsys.readouterr().out)
    assert_that({r["host"]: r["observed"] for r in records}).is_equal_to(
        {"cursor": "discovered", "codex": "absent"}
    )


@pytest.mark.usefixtures("current_cursor")
def test_os_independent_policy_can_deny_but_never_certify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Resolve the attested Cursor setting separately from the personal IDE."""
    clock = Mock(wraps=date)
    clock.today.return_value = date(2026, 12, 1)
    monkeypatch.setattr(runtime, "date", clock)
    monkeypatch.setattr(
        runtime,
        "product",
        lambda host: {
            **_cursor(host),
            "policy": "local-plugin-import-disabled",
            "os": "linux-x86_64",
        },
    )
    with pytest.raises(ValueError, match="policy-blocked skill"):
        runtime.require_parity(
            host="cursor", roles={"skill"}, mode="native-plugin", scope="user"
        )
