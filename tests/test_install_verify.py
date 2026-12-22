"""Digest pins, artifact verification and schema checks before any write."""

import hashlib
import io
import json
import os
import sys
import tarfile
from pathlib import Path
from typing import Any

import pytest
from artifact_helpers import bake_fixture, index_at
from assertpy import assert_that
from install_helpers import GOLDEN_DIGEST, profile_path, run

from ai_skills_engine import cli
from ai_skills_engine.install import delivery, verify
from ai_skills_engine.install.delivery import rollback
from ai_skills_engine.install.profile import Profile, load_profile, write_profile
from ai_skills_engine.install.selectors import SelectorKind, make_selector

pytest_plugins = ["install_helpers", "artifact_helpers"]
TAR = "fixture--tools.tar"
WRONG = "sha256:" + "0" * 64


def _snapshot(*roots: Path) -> dict[str, bytes]:
    """Record every file under the given roots.

    Args:
        *roots: Directories to record.

    Returns:
        Path to bytes.
    """
    return {
        str(path): path.read_bytes()
        for root in roots
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def _rewrite_embedded(golden: Path, change: dict[str, Any]) -> None:
    """Replace the tar's own index and re-publish a matching sidecar.

    Args:
        golden: Writable artifact directory.
        change: Top-level index keys to set.
    """
    source = golden / TAR
    output = io.BytesIO()
    with (
        tarfile.open(fileobj=io.BytesIO(source.read_bytes()), mode="r:") as before,
        tarfile.open(fileobj=output, mode="w:", format=tarfile.PAX_FORMAT) as after,
    ):
        for member in before:
            stream = before.extractfile(member) if member.isfile() else None
            data = stream.read() if stream is not None else b""
            if member.name == "index.json":
                data = json.dumps(json.loads(data) | change).encode()
                member.size = len(data)
            after.addfile(member, io.BytesIO(data) if member.isfile() else None)
    source.write_bytes(output.getvalue())
    digest = hashlib.sha256(output.getvalue()).hexdigest()
    (golden / (TAR + ".sha256")).write_text(f"{digest}  {TAR}\n")


def _corrupt(golden: Path, kind: str) -> str:
    """Break the artifact in one way.

    Args:
        golden: Writable artifact directory.
        kind: Which defect.

    Returns:
        Expected diagnostic fragment.
    """
    index = golden / "index.json"
    if kind == "tar-bytes":
        data = bytearray((golden / TAR).read_bytes())
        data[-1] ^= 1
        (golden / TAR).write_bytes(bytes(data))
        return "digest mismatch: sidecar pin"
    if kind == "catalog-format":
        index.write_text(
            json.dumps(json.loads(index.read_text()) | {"artifactFormat": 2})
        )
        return "unsupported artifactFormat 2"
    if kind == "catalog-field":
        index.write_text(json.dumps(json.loads(index.read_text()) | {"modes": {}}))
        return "'modes' was unexpected"
    if kind == "embedded-format":
        _rewrite_embedded(golden, {"artifactFormat": "1"})
        return 'unsupported artifactFormat "1"'
    if kind == "embedded-field":
        _rewrite_embedded(golden, {"signature": "x"})
        return "'signature' was unexpected"
    if kind == "sidecar":
        (golden / (TAR + ".sha256")).write_text("not a digest\n")
        return "malformed digest sidecar"
    if kind == "no-pin":
        (golden / (TAR + ".sha256")).unlink()
        return "no pinned digest"
    (golden / TAR).unlink()
    return "artifact fixture--tools.tar not found"


@pytest.mark.parametrize(
    "kind",
    [
        "tar-bytes",
        "catalog-format",
        "catalog-field",
        "embedded-format",
        "embedded-field",
        "sidecar",
        "no-pin",
        "missing-tar",
    ],
)
def test_refusals_happen_before_any_write(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """Mismatches, unknown formats and unknown fields abort with nothing written."""
    message = _corrupt(golden, kind)
    before = _snapshot(golden, consumer)
    status, _, err = run(
        capsys,
        "install",
        "--artifacts",
        str(golden),
        "--exclude",
        "package:fixture/tools",
    )
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(message)
    assert_that(_snapshot(golden, consumer)).is_equal_to(before)
    assert_that(profile_path(consumer).exists()).is_false()


@pytest.mark.parametrize(
    ("present", "winner"),
    [
        (("profile", "lock", "digest"), "profile"),
        (("lock", "digest"), "lock"),
        (("digest",), "digest"),
        ((), "sidecar"),
    ],
)
def test_pin_priority(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    present: tuple[str, ...],
    winner: str,
) -> None:
    """Profile beats lock beats --digest beats the published sidecar."""
    pins = dict.fromkeys(present, GOLDEN_DIGEST)
    if "profile" in pins:
        write_profile(
            profile_path(consumer), Profile(artifacts={"fixture/tools": WRONG})
        )
    if "lock" in pins:
        lock = {
            "lockVersion": 1,
            "packages": [{"id": "fixture/tools", "artifactDigest": WRONG}],
        }
        (Path.cwd() / "ai-skills.lock").write_text(json.dumps(lock))
    flags = ["--digest", f"fixture/tools={WRONG}"] if "digest" in pins else []
    if winner == "sidecar":
        (golden / (TAR + ".sha256")).write_text(f"{'1' * 64}  {TAR}\n")
    status, _, err = run(capsys, "install", "--artifacts", str(golden), *flags)
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(f"digest mismatch: {winner} pin")


@pytest.mark.parametrize("source", ["profile", "lock", "digest"])
def test_sidecar_is_not_read_when_a_higher_pin_exists(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    source: str,
) -> None:
    """A higher-priority pin wins without ever opening the (corrupt) sidecar."""
    (golden / (TAR + ".sha256")).write_bytes(b"\xff\xfe not a sidecar")
    reads: list[str] = []
    original = verify._sidecar

    def spy(directory: Path, package: str) -> str | None:
        """Record any sidecar read before delegating.

        Args:
            directory: Artifact directory.
            package: Package ID.

        Returns:
            The real reader's result.
        """
        reads.append(package)
        return original(directory, package)

    monkeypatch.setattr(verify, "_sidecar", spy)
    flags: list[str] = []
    if source == "profile":
        write_profile(
            profile_path(consumer), Profile(artifacts={"fixture/tools": GOLDEN_DIGEST})
        )
    elif source == "lock":
        lock = {
            "lockVersion": 1,
            "packages": [{"id": "fixture/tools", "artifactDigest": GOLDEN_DIGEST}],
        }
        (Path.cwd() / "ai-skills.lock").write_text(json.dumps(lock))
    else:
        flags = ["--digest", GOLDEN_DIGEST]
    status, report, err = run(
        capsys, "install", "--artifacts", str(golden), "--dry-run", *flags
    )
    assert_that(status).described_as(err).is_zero()
    assert_that(report["packages"][0]["pin"] if report else None).is_equal_to(source)
    assert_that(reads).is_empty()


def _unreadable_sidecar(path: Path, kind: str) -> None:
    """Make an existing sidecar undecodable or unreadable.

    Args:
        path: Sidecar path.
        kind: ``utf8`` for invalid bytes, ``permission`` for mode 000.
    """
    if kind == "utf8":
        path.write_bytes(b"\xff" * 64 + b"  " + TAR.encode() + b"\n")
    else:
        path.chmod(0o000)


@pytest.mark.parametrize(
    "kind",
    [
        "utf8",
        pytest.param(
            "permission",
            marks=pytest.mark.skipif(
                sys.platform == "win32" or os.geteuid() == 0,
                reason="needs POSIX file permissions enforced for a non-root user",
            ),
        ),
    ],
)
def test_unreadable_sidecar_is_reported_cleanly(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """Undecodable or unreadable sidecars are install errors, not tracebacks."""
    sidecar = golden / (TAR + ".sha256")
    _unreadable_sidecar(sidecar, kind)
    try:
        status, _, err = run(capsys, "install", "--artifacts", str(golden))
    finally:
        sidecar.chmod(0o644)
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(f"{sidecar}: unreadable digest sidecar")
    assert_that(err).does_not_contain("Traceback")
    assert_that(profile_path(consumer).exists()).is_false()


def test_each_pin_source_verifies(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A correct pin from any source verifies and is recorded as such."""
    (golden / (TAR + ".sha256")).unlink()
    status, report, _ = run(
        capsys,
        "install",
        "--artifacts",
        str(golden),
        "--digest",
        GOLDEN_DIGEST,
        "--dry-run",
    )
    assert_that(status).is_zero()
    assert_that(report["packages"] if report else None).is_equal_to(
        [{"digest": GOLDEN_DIGEST, "id": "fixture/tools", "pin": "digest"}]
    )
    lock = {
        "lockVersion": 1,
        "packages": [{"id": "fixture/tools", "artifactDigest": GOLDEN_DIGEST}],
    }
    (Path.cwd() / "ai-skills.lock").write_text(json.dumps(lock))
    status, report, _ = run(capsys, "install", "--artifacts", str(golden))
    assert_that(report["packages"][0]["pin"] if report else None).is_equal_to("lock")
    status, report, _ = run(capsys, "install", "--artifacts", str(golden))
    assert_that(report["packages"][0]["pin"] if report else None).is_equal_to("profile")


@pytest.mark.parametrize(
    ("lock", "message"),
    [
        ({"lockVersion": 2, "packages": []}, "unsupported lockVersion 2"),
        ({"lockVersion": 1, "packages": {}}, "packages must be a list"),
        ({"lockVersion": 1, "packages": [{"id": "fixture/tools"}]}, "need id and"),
        (
            {
                "lockVersion": 1,
                "packages": [{"id": "fixture/tools", "artifactDigest": "x"}],
            },
            "artifactDigest is malformed",
        ),
    ],
)
def test_repository_lock_pins_are_strict(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    lock: dict[str, Any],
    message: str,
) -> None:
    """An unreadable repository lock never falls back to weaker pins."""
    (Path.cwd() / "ai-skills.lock").write_text(json.dumps(lock))
    status, _, err = run(capsys, "install", "--artifacts", str(golden))
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(message)


@pytest.mark.parametrize(
    ("flags", "message"),
    [
        (["--digest", WRONG.replace("sha256:", "md5:")], "expected sha256:<64 hex>"),
        (["--digest", f"other/pkg={GOLDEN_DIGEST}"], "unselected package"),
        (
            ["--digest", WRONG, "--exclude", "capability:absent/x:skill/y"],
            "stale selector",
        ),
        (["--exclude", "skill:fixture/tools"], "invalid exclude"),
        (["--exclude", "package:Fixture"], "invalid package ID"),
        (["--deny-origin", ""], "invalid origin"),
        (["--global", "--project"], "Choose only one scope"),
        (["--global", "--scope", "project"], "contradicts"),
    ],
)
def test_invalid_flags_are_refused(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    message: str,
) -> None:
    """Malformed selectors, origins and digests fail with a specific message."""
    status, _, err = run(capsys, "install", "--artifacts", str(golden), *flags)
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(message)


def test_digest_flag_cannot_contradict_a_recorded_pin(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """An explicit --digest that disagrees with the winning pin is an error."""
    write_profile(
        profile_path(consumer), Profile(artifacts={"fixture/tools": GOLDEN_DIGEST})
    )
    status, _, err = run(
        capsys, "install", "--artifacts", str(golden), "--digest", WRONG
    )
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("contradicts the profile pin")


@pytest.mark.parametrize(
    "second",
    [f"fixture/tools={WRONG}", WRONG],
    ids=["qualified", "bare"],
)
def test_conflicting_digest_flags_for_one_package_fail(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str], second: str
) -> None:
    """Two different --digest values for one package never silently pick one."""
    flags = ["--digest", f"fixture/tools={GOLDEN_DIGEST}", "--digest", second]
    status, _, err = run(capsys, "install", "--artifacts", str(golden), *flags)
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(
        f"conflicting --digest values for fixture/tools: {GOLDEN_DIGEST} and {WRONG}"
    )
    assert_that(profile_path(consumer).exists()).is_false()


def test_identical_repeated_digest_flags_are_tolerated(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Repeating the same pin, in either spelling, is not a conflict."""
    flags = ["--digest", f"fixture/tools={GOLDEN_DIGEST}", "--digest", GOLDEN_DIGEST]
    status, report, err = run(
        capsys, "install", "--artifacts", str(golden), "--dry-run", *flags
    )
    assert_that(status).described_as(err).is_zero()
    assert_that(report["packages"] if report else None).is_equal_to(
        [{"digest": GOLDEN_DIGEST, "id": "fixture/tools", "pin": "digest"}]
    )


def test_frozen_installs_only_the_pinned_digest(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--frozen needs a recorded pin, refuses a different digest and writes nothing."""
    status, _, err = run(capsys, "install", "--artifacts", str(golden), "--frozen")
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("--frozen needs a pin in the profile or lock")
    path = profile_path(consumer)
    write_profile(
        path,
        Profile(
            artifacts={"fixture/tools": GOLDEN_DIGEST},
            exclude=(
                make_selector(SelectorKind.CAPABILITY, "fixture/tools:skill/peer"),
                make_selector(SelectorKind.CAPABILITY, "fixture/tools:skill/start"),
            ),
        ),
    )
    recorded = path.read_bytes()
    status, report, _ = run(capsys, "install", "--artifacts", str(golden), "--frozen")
    assert_that(status).is_zero()
    assert_that(report["kept"]["capabilities"] if report else None).is_equal_to([])
    assert_that(report["profile"]["written"] if report else None).is_false()
    _corrupt(golden, "tar-bytes")
    status, _, err = run(capsys, "update", "--artifacts", str(golden), "--frozen")
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("digest mismatch: profile pin " + GOLDEN_DIGEST)
    status, _, err = run(
        capsys, "install", "--artifacts", str(golden), "--frozen", "--deny-origin", "x"
    )
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("--frozen restores recorded pins and selection")
    assert_that(path.read_bytes()).is_equal_to(recorded)


@pytest.mark.parametrize("name", ["team_helper", "TeamHelper"])
def test_install_published_skill_name(
    artifact_repo: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
) -> None:
    """Keep the published destination even when it differs from the ID slug."""
    manifest = artifact_repo / "ai-skills.yaml"
    manifest.write_text(manifest.read_text().replace("peer", "team-helper"))
    source = artifact_repo / "skills/team-helper"
    (artifact_repo / "skills/peer").rename(source)
    entry = source / "SKILL.md"
    entry.write_text(entry.read_text().replace("name: peer", f"name: {name}"))
    directory = artifact_repo / "dist"
    bake_fixture(root=artifact_repo, destination=directory)
    capabilities = index_at(directory)["packages"][0]["capabilities"]
    skill = next(
        c for c in capabilities if c["id"] == "fixture/tools:skill/team-helper"
    )
    assert_that(skill["names"]).is_equal_to([name])
    for args in (
        ("install", "--global", "--artifacts", str(directory), "-a", "codex", "-y"),
        ("update", "--global"),
    ):
        status, _, error = run(capsys, *args)
        assert_that(status).described_as(error).is_zero()
        assert_that(
            (consumer / ".codex/skills" / name / "SKILL.md").is_file()
        ).is_true()


def _set_skill_name(root: Path, slug: str, name: str) -> None:
    """Change only the published spelling in a fixture skill."""
    entry = root / "skills" / slug / "SKILL.md"
    entry.write_text(entry.read_text().replace(f"name: {slug}", f"name: {name}"))


@pytest.mark.parametrize(
    "start, peer, error",
    [
        ("start", "Start", "selection.namespace-collision skill/start"),
        ("café", "cafe\u0301", "selection.namespace-collision skill/café"),
        ("start", "a/b", "invalid skill destination"),
    ],
)
def test_build_rejects_invalid_skill_destination(
    artifact_repo: Path, start: str, peer: str, error: str
) -> None:
    """Reject collisions and unsafe names before creating the output parent."""
    _set_skill_name(artifact_repo, "start", start)
    _set_skill_name(artifact_repo, "peer", peer)
    directory = artifact_repo / "dist/artifacts"
    with pytest.raises(ValueError, match=error):
        bake_fixture(root=artifact_repo, destination=directory)
    assert_that(directory.parent.exists()).is_false()


def _rename_fixture(
    root: Path, capsys: pytest.CaptureFixture[str], old: str, new: str
) -> Path:
    """Install a published skill and prepare its next generation."""
    _set_skill_name(root, "start", old)
    first = root / "first"
    bake_fixture(root=root, destination=first)
    status, _, error = run(
        capsys, "install", "--global", "--artifacts", str(first), "-a", "codex", "-y"
    )
    assert_that(status).described_as(error).is_zero()
    if old == new:
        return first
    entry = root / "skills/start/SKILL.md"
    entry.write_text(entry.read_text().replace(f"name: {old}", f"name: {new}"))
    second = root / "second"
    bake_fixture(root=root, destination=second)
    return second


@pytest.mark.parametrize(
    "old,new", [("start", "Start"), ("café", "cafe\u0301"), ("cafe\u0301", "café")]
)
def test_managed_skill_rename(
    artifact_repo: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    old: str,
    new: str,
) -> None:
    """Update spelling and contents together and undo both on rollback."""
    second = _rename_fixture(artifact_repo, capsys, old, new)
    parent = consumer / ".codex/skills"
    before = _snapshot(parent, profile_path(consumer).parent)
    before.pop(str(profile_path(consumer).with_suffix(".rollback")))
    status, _, error = run(capsys, "update", "--global", "--artifacts", str(second))
    assert_that(status).described_as(error).is_zero()
    assert_that(sorted(p.name for p in parent.iterdir())).contains_only(new, "peer")
    assert_that((parent / new / "SKILL.md").read_text()).contains(f"name: {new}")
    receipt = load_profile(profile_path(consumer)).receipts["fixture/tools"]
    assert_that(receipt["paths"]).contains_key(f".codex/skills/{new}/SKILL.md")
    rollback(profile_path(consumer))
    assert_that(_snapshot(parent, profile_path(consumer).parent)).is_equal_to(before)


def test_upgrade_id_based_receipt(
    artifact_repo: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Recreate the old engine's ID-based receipt without changing the artifact."""
    directory = _rename_fixture(artifact_repo, capsys, "Start", "Start")
    parent = consumer / ".codex/skills"
    (parent / "Start").rename(parent / "stage").rename(parent / "start")
    path = profile_path(consumer)
    path.write_text(path.read_text().replace("/Start/", "/start/"))
    previous = path.read_bytes()
    for _ in range(2):
        status, _, error = run(
            capsys, "update", "--global", "--artifacts", str(directory)
        )
        assert_that(status).described_as(error).is_zero()
        assert_that([p.name for p in parent.iterdir()]).contains_only("Start", "peer")
        assert_that(path.read_text()).contains("/Start/SKILL.md")
    rollback(path)
    assert_that([p.name for p in parent.iterdir()]).contains_only("start", "peer")
    assert_that(path.read_bytes()).is_equal_to(previous)


@pytest.mark.parametrize("step", [1, 2])
def test_retry_after_rename_crash(
    artifact_repo: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    step: int,
) -> None:
    """A pending rename blocks planning until rollback restores the old generation."""
    second = _rename_fixture(artifact_repo, capsys, "start", "Start")
    before = _snapshot(consumer)
    update = ["update", "--global", "--artifacts", str(second)]
    rename = Path.rename

    def crash(source: Path, target: Path) -> Path:
        result = rename(source, target)
        if (step == 1 and source.name == "start") or (
            step == 2 and target.name == "Start"
        ):
            raise KeyboardInterrupt
        return result

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", crash)
        patch.setattr(delivery, "_restore", lambda *args, **kwargs: None)
        with pytest.raises(KeyboardInterrupt):
            cli.main(update)
    capsys.readouterr()
    interrupted = _snapshot(consumer)
    for command in (
        update,
        ["install", "--global", "--artifacts", str(second), "-a", "codex", "-y"],
        ["remove", "--global", "-a", "codex"],
    ):
        assert_that(cli.main(command)).is_equal_to(1)
        assert_that(capsys.readouterr().err).is_equal_to(
            f"{command[0]}: interrupted transaction: run sk rollback before retrying\n"
        )
        assert_that(_snapshot(consumer)).is_equal_to(interrupted)

    assert_that(cli.main(["rollback", "--global"])).is_zero()
    assert_that(_snapshot(consumer)).is_equal_to(before)
    assert_that(cli.main(update)).is_zero()
    assert_that([p.name for p in (consumer / ".codex/skills").iterdir()]).contains_only(
        "Start", "peer"
    )


@pytest.mark.parametrize("retry", [False, True])
def test_interrupted_skill_rename(
    artifact_repo: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    retry: bool,
) -> None:
    """A failure between directory moves restores the prior generation."""
    second = _rename_fixture(artifact_repo, capsys, "start", "Start")
    before = _snapshot(consumer)
    rename = Path.rename

    def interrupt(source: Path, target: Path) -> Path:
        if source.name.startswith(".ai-skills-rename-") and (
            retry or target.name == "Start"
        ):
            raise OSError("interrupted skill rename")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", interrupt)
    status, _, error = run(capsys, "update", "--global", "--artifacts", str(second))
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("interrupted skill rename")
    if retry:
        assert_that(error).contains("recovery incomplete")
        monkeypatch.setattr(Path, "rename", rename)
        rollback(profile_path(consumer))
    else:
        assert_that(error).does_not_contain("incomplete")
    assert_that(_snapshot(consumer)).is_equal_to(before)
    assert_that([p.name for p in (consumer / ".codex/skills").iterdir()]).contains_only(
        "start", "peer"
    )


@pytest.mark.parametrize("file", ["SKILL.md", "personal.txt"])
def test_skill_rename_protects_local_files(
    artifact_repo: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    file: str,
) -> None:
    """Refuse both modified tracked files and extra files before moving."""
    second = _rename_fixture(artifact_repo, capsys, "start", "Start")
    (consumer / ".codex/skills/start" / file).write_text("personal")
    before = _snapshot(consumer)
    status, _, error = run(capsys, "update", "--global", "--artifacts", str(second))
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("edited" if file == "SKILL.md" else "unowned")
    assert_that(_snapshot(consumer)).is_equal_to(before)


def test_unowned_skill_spelling(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A same-key directory with no receipt is never adopted."""
    entry = consumer / ".codex/skills/Start/SKILL.md"
    entry.parent.mkdir(parents=True)
    entry.write_text("personal")
    before = _snapshot(consumer)
    status, _, error = run(
        capsys, "install", "--global", "--artifacts", str(golden), "-a", "codex", "-y"
    )
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("unowned destination", "aside first")
    assert_that(_snapshot(consumer)).is_equal_to(before)


@pytest.mark.parametrize(
    "start, peer", [("start", "Start"), (None, "Start"), ("café", "cafe\u0301")]
)
def test_install_rejects_case_colliding_skills(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    start: str | None,
    peer: str,
) -> None:
    """Reject collisions with a published name or legacy ID before writing."""
    packages = index_at(golden)["packages"]
    for skill in packages[0]["capabilities"]:
        if skill["id"].endswith("/peer"):
            skill["names"] = [peer]
        elif start is None:
            del skill["names"]
        else:
            skill["names"] = [start]
    _rewrite_embedded(golden, {"packages": packages})
    status, _, error = run(
        capsys, "install", "--global", "--artifacts", str(golden), "-a", "codex", "-y"
    )
    assert_that(status).is_equal_to(1)
    assert_that(error).contains(
        "skill destination collision", "skill/peer", "skill/start"
    )
    assert_that(list(consumer.iterdir())).is_empty()


def test_install_legacy_skill_without_names(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Both the catalog and embedded index may lack the legacy skill name."""
    catalog = index_at(golden)
    for skill in catalog["packages"][0]["capabilities"]:
        del skill["names"]
    (golden / "index.json").write_text(json.dumps(catalog))
    _rewrite_embedded(golden, {"packages": catalog["packages"]})
    status, _, error = run(
        capsys, "install", "--global", "--artifacts", str(golden), "-a", "codex", "-y"
    )
    assert_that(status).described_as(error).is_zero()
    for name in ("peer", "start"):
        assert_that(
            (consumer / ".codex/skills" / name / "SKILL.md").is_file()
        ).is_true()


@pytest.mark.parametrize(
    "names",
    [
        [],
        [""],
        ["one", "two"],
        ["../escape"],
        ["a/b"],
        ["a\\b"],
        ["."],
        [".."],
        [".git"],
        [".ai-skills-rename-example"],
        [".AI-SKILLS-RENAME-example"],
        ["bad\nname"],
        ["bad\x7fname"],
    ],
)
def test_install_rejects_invalid_skill_names(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str], names: list[str]
) -> None:
    """Only an absent names field permits falling back to the ID."""
    packages = index_at(golden)["packages"]
    packages[0]["capabilities"][0]["names"] = names
    _rewrite_embedded(golden, {"packages": packages})
    status, _, error = run(
        capsys, "install", "--global", "--artifacts", str(golden), "-a", "codex", "-y"
    )
    assert_that(status).is_equal_to(1)
    assert_that(error).contains("invalid skill destination")
    assert_that(list(consumer.iterdir())).is_empty()
