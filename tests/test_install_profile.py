"""Consumer profile persistence, update replay and stale selectors."""

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any

import pytest
import yaml
from assertpy import assert_that
from install_helpers import GOLDEN_DIGEST, build_two_hop, profile_path, run

from ai_skills_engine import cli
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.profile import (
    PROFILE_HOSTS,
    Profile,
    default_path,
    load_profile,
    parse_profile,
    write_profile,
)

pytest_plugins = ["artifact_helpers", "install_helpers"]
OWN = "capability:z/tools:skill/own"
VENDOR_Q = "github.com/fixture/q"
API = "apiVersion: ai-skills.dev/selection/v1\n"


def _add_extra(document: dict[str, Any], z: Path) -> None:
    """Publish a changed Z package that still contains every old ID.

    Args:
        document: Z manifest.
        z: Z snapshot root.
    """
    (z / "skills/extra").mkdir()
    (z / "skills/extra/SKILL.md").write_text(
        "---\nname: extra\ndescription: Fixture.\n---\n\n# Extra\n"
    )
    document["packages"][0]["capabilities"].append(
        {"id": "extra", "path": "skills/extra"}
    )


def _drop_own(document: dict[str, Any], z: Path) -> None:
    """Publish a Z package without ``own``.

    Args:
        document: Z manifest.
        z: Z snapshot root (unchanged).
    """
    del z
    document["packages"][0]["capabilities"] = [
        item for item in document["packages"][0]["capabilities"] if item["id"] != "own"
    ]


def _install(capsys: pytest.CaptureFixture[str], artifacts: Path) -> dict[str, Any]:
    """Install excluding ``own`` and denying an absent origin.

    Args:
        capsys: Output capture.
        artifacts: Artifact directory.

    Returns:
        Install report.
    """
    status, report, err = run(
        capsys,
        "install",
        "--artifacts",
        str(artifacts),
        "--exclude",
        OWN,
        "--deny-origin",
        VENDOR_Q,
    )
    assert_that(status).described_as(err).is_zero()
    return report or {}


def test_install_persists_excludes_denies_and_pins(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The profile records every package pin plus the consumer's choices."""
    artifacts = build_two_hop(tmp_path / "src", tmp_path / "out")
    report = _install(capsys, artifacts)
    path = profile_path(consumer)
    assert_that(report["profile"]).is_equal_to(
        {"path": str(path), "written": True, "changed": True}
    )
    document = yaml.safe_load(path.read_text())
    assert_that(document).is_equal_to(
        {
            "apiVersion": "ai-skills.dev/selection/v1",
            "artifacts": {item["id"]: item["digest"] for item in report["packages"]},
            "receipts": {
                item["id"]: {"digest": item["digest"], "attestation": "none"}
                for item in report["packages"]
            },
            "exclude": [{"capability": "z/tools:skill/own"}],
            "deny": [{"origin": VENDOR_Q}],
            "modes": {},
        }
    )
    assert_that(sorted(document["artifacts"])).is_equal_to(
        ["x/tools", "y/tools", "z/tools"]
    )
    assert_that(report["kept"]["capabilities"]).does_not_contain("z/tools:skill/own")
    assert_that(sorted(path.parent.iterdir())).is_equal_to([path])


def test_update_replays_profile_against_a_new_artifact(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``update`` moves pins to the new digests and keeps the old excludes."""
    old = build_two_hop(tmp_path / "old-src", tmp_path / "old")
    before = _install(capsys, old)
    new = build_two_hop(tmp_path / "new-src", tmp_path / "new", _add_extra)
    status, _, err = run(capsys, "install", "--artifacts", str(new))
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("z/tools: digest mismatch: profile pin")
    status, report, err = run(capsys, "update", "--artifacts", str(new))
    assert_that(status).described_as(err).is_zero()
    report = report or {}
    pins = {item["id"]: item["digest"] for item in report["packages"]}
    old_pins = {item["id"]: item["digest"] for item in before["packages"]}
    assert_that(pins["z/tools"]).is_not_equal_to(old_pins["z/tools"])
    assert_that(report["kept"]["capabilities"]).contains("z/tools:skill/extra")
    assert_that(report["kept"]["capabilities"]).does_not_contain("z/tools:skill/own")
    assert_that(load_profile(profile_path(consumer)).artifacts).is_equal_to(pins)


@pytest.mark.parametrize("dry", [True, False])
def test_stale_selector_fails_update_by_name(
    tmp_path: Path, consumer: Path, capsys: pytest.CaptureFixture[str], dry: bool
) -> None:
    """A persisted exclude that no longer matches anything stops the update."""
    _install(capsys, build_two_hop(tmp_path / "old-src", tmp_path / "old"))
    path = profile_path(consumer)
    recorded = path.read_bytes()
    new = build_two_hop(tmp_path / "new-src", tmp_path / "new", _drop_own)
    flags = ["--dry-run"] if dry else []
    status, _, err = run(capsys, "update", "--artifacts", str(new), *flags)
    assert_that(status).is_equal_to(1)
    assert_that(err).contains(f"stale selector matches nothing: profile {OWN}")
    assert_that(path.read_bytes()).is_equal_to(recorded)


def test_stale_package_pin_fails_update(
    tmp_path: Path, consumer: Path, golden: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A recorded package missing from the new artifact is named."""
    _install(capsys, build_two_hop(tmp_path / "src", tmp_path / "out"))
    status, _, err = run(capsys, "update", "--artifacts", str(golden))
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("stale profile entry: artifacts.x/tools")


def test_update_without_profile_and_dry_run(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``update`` needs an install first; ``--dry-run`` never writes."""
    status, _, err = run(capsys, "update", "--artifacts", str(golden))
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("profile records no artifacts")
    status, report, _ = run(capsys, "install", "--artifacts", str(golden), "--dry-run")
    assert_that(status).is_zero()
    assert_that(report["profile"]["written"] if report else None).is_false()
    assert_that(profile_path(consumer).exists()).is_false()


def _text(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    """Run an engine command without ``--json`` and return its last line.

    Args:
        capsys: Output capture.
        *args: Command and arguments.

    Returns:
        Exit status and the final (profile) report line.
    """
    status = cli.main(list(args))
    return status, capsys.readouterr().out.splitlines()[-1]


def test_dry_run_reports_a_pending_profile_change(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A dry run with changes says so in text and JSON; nothing is written."""
    path = profile_path(consumer)
    args = ["install", "--artifacts", str(golden), "--dry-run"]
    args += ["--exclude", "package:fixture/tools"]
    status, report, _ = run(capsys, *args)
    assert_that(status).is_zero()
    assert_that(report["profile"] if report else None).is_equal_to(
        {"path": str(path), "written": False, "changed": True}
    )
    assert_that(_text(capsys, *args)).is_equal_to(
        (0, f"install: profile would be written (dry run): {path}")
    )
    assert_that(path.exists()).is_false()


def test_profile_state_reports_unchanged_and_frozen(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """``unchanged`` means no difference; ``--frozen`` never hides a pending one."""
    path = profile_path(consumer)
    args = ["install", "--artifacts", str(golden)]
    assert_that(_text(capsys, *args)).is_equal_to(
        (0, f"install: profile written: {path}")
    )
    _status, report, _ = run(capsys, *args, "--dry-run")
    assert_that(report["profile"] if report else None).is_equal_to(
        {"path": str(path), "written": False, "changed": False}
    )
    assert_that(_text(capsys, *args, "--dry-run")).is_equal_to(
        (0, f"install: profile unchanged: {path}")
    )
    lock = {
        "lockVersion": 1,
        "packages": [{"id": "fixture/tools", "artifactDigest": GOLDEN_DIGEST}],
    }
    write_profile(path, Profile())
    (Path.cwd() / "ai-skills.lock").write_text(json.dumps(lock))
    recorded = path.read_bytes()
    assert_that(_text(capsys, *args, "--frozen")).is_equal_to(
        (0, f"install: profile not written (--frozen): {path}")
    )
    assert_that(path.read_bytes()).is_equal_to(recorded)


def test_profile_write_is_atomic(
    golden: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed rename leaves the old profile intact and no temporary file."""
    path = profile_path(consumer)
    write_profile(path, Profile())
    recorded = path.read_bytes()

    def interrupted(*_args: object) -> None:
        """Simulate a crash between write and rename.

        Raises:
            OSError: Always.
        """
        raise OSError("interrupted")

    monkeypatch.setattr("ai_skills_engine.atomic_write.os.replace", interrupted)
    status = cli.main(["install", "--artifacts", str(golden)])
    captured = capsys.readouterr()
    assert_that(status).is_equal_to(1)
    assert_that(captured.err).contains(f"cannot write profile {path}: interrupted")
    assert_that(captured.out).is_empty()
    assert_that(path.read_bytes()).is_equal_to(recorded)
    assert_that(sorted(item.name for item in path.parent.iterdir())).is_equal_to(
        [path.name]
    )


@pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs POSIX directory permissions enforced for a non-root user",
)
def test_unwritable_profile_directory_is_reported_without_traceback(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A read-only config directory yields a diagnostic and exit status 1."""
    path = profile_path(consumer)
    path.parent.mkdir(parents=True)
    path.parent.chmod(0o555)
    try:
        status, report, err = run(capsys, "install", "--artifacts", str(golden))
    finally:
        path.parent.chmod(0o755)
    assert_that(status).is_equal_to(1)
    assert_that(report).is_none()
    assert_that(err).starts_with(f"install: cannot write profile {path}: ")
    assert_that(err).does_not_contain("Traceback")
    assert_that(path.exists()).is_false()


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("apiVersion: ai-skills.dev/selection/v2\n", "apiVersion must be"),
        ("apiVersion: ai-skills.dev/selection/v1\nextra: 1\n", "unknown key"),
        (f"{API}modes: {{codex: plugin}}\n", "expected one of"),
        (f"{API}modes: {{Codex: user-explode}}\n", "unknown host"),
        (f"{API}modes: {{notepad: user-explode}}\n", "unknown host"),
        (f"{API}modes: {{codex: [user-explode]}}\n", "expected one of"),
        (f"{API}modes: {{codex: {{}}}}\n", "expected one of"),
        ("apiVersion: a\napiVersion: b\n", "duplicate key"),
        (
            "apiVersion: ai-skills.dev/selection/v1\nartifacts: {x/y: sha256:00}\n",
            "expected sha256",
        ),
        (
            (
                "apiVersion: ai-skills.dev/selection/v1\n"
                "exclude: [{resource: x/y:resource/z}]\n"
            ),
            "unknown profile exclude kind",
        ),
        ("apiVersion: ai-skills.dev/selection/v1\ndeny: [github.com/x]\n", "origin"),
        ("- not a mapping\n", "expected a mapping"),
        (f"{API}artifacts: 0\n", "artifacts must be a mapping"),
        (f"{API}artifacts: false\n", "artifacts must be a mapping"),
        (f"{API}exclude: ''\n", "exclude must be a list"),
        (f"{API}exclude: 0\n", "exclude must be a list"),
        (f"{API}deny: false\n", "deny must be a list"),
        (f"{API}deny: ''\n", "deny must be a list"),
        (f"{API}modes: 0\n", "modes must be a mapping"),
    ],
)
def test_profile_reading_is_strict(text: str, message: str) -> None:
    """Unknown versions, keys and malformed values fail."""
    with pytest.raises(InstallError, match=message):
        parse_profile(text, source="selection.yaml")


@pytest.mark.parametrize(
    "body",
    [
        "",
        "artifacts:\nexclude:\ndeny:\nmodes:\n",
        "artifacts: null\nexclude: ~\ndeny: null\nmodes: null\n",
    ],
    ids=["absent", "empty-values", "explicit-null"],
)
def test_absent_or_null_fields_mean_empty(body: str) -> None:
    """The documented contract: absent and YAML ``null`` fields are empty."""
    assert_that(parse_profile(API + body, source="selection.yaml")).is_equal_to(
        Profile()
    )


def _unreadable_profile(path: Path, kind: str) -> None:
    """Write a profile that cannot be decoded or opened.

    Args:
        path: Profile path.
        kind: ``utf8`` for invalid bytes, ``permission`` for mode 000.
    """
    path.parent.mkdir(parents=True)
    if kind == "utf8":
        path.write_bytes(API.encode() + b"deny: [{origin: \xff\xfe}]\n")
    else:
        write_profile(path, Profile())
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
def test_unreadable_profile_is_reported_cleanly(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str], kind: str
) -> None:
    """Undecodable or unreadable profiles exit 1 with a diagnostic, not a traceback."""
    path = profile_path(consumer)
    _unreadable_profile(path, kind)
    try:
        status, report, err = run(capsys, "install", "--artifacts", str(golden))
    finally:
        path.chmod(0o644)
    assert_that(status).is_equal_to(1)
    assert_that(report).is_none()
    assert_that(err).starts_with(f"install: {path}: unreadable profile (")
    assert_that(err).does_not_contain("Traceback")


def test_profile_location_honours_absolute_xdg_only(tmp_path: Path) -> None:
    """A relative ``XDG_CONFIG_HOME`` is ignored, as for the source cache."""
    home = tmp_path / "home"
    assert_that(default_path(env={}, home=home)).is_equal_to(
        home / ".config/ai-skills/selection.yaml"
    )
    assert_that(default_path(env={"XDG_CONFIG_HOME": "rel"}, home=home)).is_equal_to(
        home / ".config/ai-skills/selection.yaml"
    )
    assert_that(
        default_path(env={"XDG_CONFIG_HOME": str(tmp_path / "cfg")}, home=home)
    ).is_equal_to(tmp_path / "cfg/ai-skills/selection.yaml")


def test_text_report_lists_verification_and_kept_set(
    golden: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Without ``--json`` the report is one tab-separated record per line."""
    status = cli.main(
        [
            "install",
            "--artifacts",
            str(golden),
            "--exclude",
            "package:fixture/tools",
            "-a",
            "codex",
            "-y",
            "--scope",
            "user",
        ]
    )
    lines = capsys.readouterr().out.splitlines()
    assert_that(status).is_zero()
    assert_that(lines.pop(0)).contains("installed=none", "target=")
    assert_that(lines[0]).starts_with("verified\tfixture/tools\tsha256:")
    assert_that(lines[1:3]).is_equal_to(
        [
            "remove\tfixture/tools:resource/shared\texcluded by package:fixture/tools",
            "remove\tfixture/tools:skill/peer\texcluded by package:fixture/tools",
        ]
    )
    assert_that(lines[-1]).is_equal_to(
        f"install: profile written: {profile_path(consumer)}"
    )


def test_profile_modes_round_trip_and_survive_engine_writes(tmp_path: Path) -> None:
    """Delivery modes per host parse, serialize sorted and are preserved."""
    text = f"{API}modes:\n  cursor: repo-materialize\n  codex: user-explode\n"
    profile = parse_profile(text, source="selection.yaml")
    assert_that(dict(profile.modes)).is_equal_to(
        {"codex": "user-explode", "cursor": "repo-materialize"},
    )
    path = tmp_path / "selection.yaml"
    write_profile(path, profile)
    document = yaml.safe_load(path.read_text())
    assert_that(list(document["modes"])).is_equal_to(["codex", "cursor"])
    assert_that(load_profile(path)).is_equal_to(profile)


def test_profile_hosts_match_the_gateway_host_table() -> None:
    """Both profile readers accept exactly the hosts the gateway registers."""
    adapters = Path(__file__).resolve().parents[1] / "npm/ai-skills/lib/adapters"
    gateway = {
        match.group(1)
        for path in adapters.glob("*/host.ts")
        for match in re.finditer(
            r'^  id: "([a-z0-9-]+)",$', path.read_text(), re.MULTILINE
        )
    }
    assert_that(gateway).is_equal_to(set(PROFILE_HOSTS))


def test_engine_writes_keep_modes_written_meanwhile(tmp_path: Path) -> None:
    """The engine keeps the gateway's modes on disk when it rewrites the profile."""
    path = tmp_path / "selection.yaml"
    path.write_text(f"{API}modes:\n  codex: repo-materialize\n")
    write_profile(path, Profile(artifacts={}, modes={}))
    assert_that(dict(load_profile(path).modes)).is_equal_to(
        {"codex": "repo-materialize"}
    )
    assert_that(path.with_name("selection.yaml.lock").exists()).is_false()


def test_profile_lock_contention_is_a_controlled_error(
    tmp_path: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A profile held by another writer fails the command with a diagnostic."""
    from ai_skills_engine.install import profile as profile_module

    monkeypatch.setattr(profile_module, "LOCK_WAIT_SECONDS", 0.1)
    artifacts = build_two_hop(tmp_path / "src", tmp_path / "out")
    path = profile_path(consumer)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.with_name("selection.yaml.lock").write_text("1\n")
    status, _, err = run(capsys, "install", "--artifacts", str(artifacts))
    assert_that(status).is_equal_to(1)
    assert_that(err).contains("locked by another writer")
    assert_that(err).does_not_contain("Traceback")


def test_lock_release_keeps_a_successor_lock(tmp_path: Path) -> None:
    """Releasing a lock that was broken and retaken leaves the successor's."""
    from ai_skills_engine.install.profile import profile_lock

    path = tmp_path / "selection.yaml"
    lock = path.with_name("selection.yaml.lock")
    with profile_lock(path):
        lock.write_text("successor\n")
    assert_that(lock.read_text()).is_equal_to("successor\n")


def test_profile_lock_admits_one_writer_when_a_breaker_pauses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A breaker paused after its age check never lets two writers in.

    The owner's lock is aged past the stale threshold. A second writer (the
    breaker) is paused right before it unlinks that lock; meanwhile the owner
    releases and a successor tries to acquire. When the breaker resumes, at
    most one writer may ever be inside the lock.
    """
    import linecache
    import threading

    from ai_skills_engine.install import profile as module

    monkeypatch.setattr(module, "LOCK_WAIT_SECONDS", 5.0)
    path = tmp_path / "selection.yaml"
    lock = path.with_name("selection.yaml.lock")
    active: list[str] = []
    peak = [0]
    mutex = threading.Lock()

    def enter(name: str) -> None:
        with mutex:
            active.append(name)
            peak[0] = max(peak[0], len(active))

    def leave(name: str) -> None:
        with mutex:
            active.remove(name)

    owner_in = threading.Event()
    release_owner = threading.Event()

    def owner() -> None:
        with module.profile_lock(path):
            enter("owner")
            owner_in.set()
            release_owner.wait(5)
            leave("owner")

    paused = threading.Event()
    resume = threading.Event()

    def tracer(frame: Any, event: str, arg: object) -> Any:
        del arg
        if (
            event == "line"
            and frame.f_code.co_filename == module.__file__
            and not paused.is_set()
            and linecache.getline(frame.f_code.co_filename, frame.f_lineno).strip()
            == "lock.unlink(missing_ok=True)"
        ):
            paused.set()
            resume.wait(5)
        return tracer

    def breaker() -> None:
        sys.settrace(tracer)
        try:
            with module.profile_lock(path):
                enter("breaker")
                time.sleep(0.3)
                leave("breaker")
        finally:
            sys.settrace(None)

    successor_in = threading.Event()

    def successor() -> None:
        with module.profile_lock(path):
            enter("successor")
            successor_in.set()
            time.sleep(0.3)
            leave("successor")

    threads = [threading.Thread(target=owner)]
    threads[0].start()
    assert_that(owner_in.wait(5)).is_true()
    stale = time.time() - 3600
    os.utime(lock, (stale, stale))
    threads.append(threading.Thread(target=breaker))
    threads[1].start()
    assert_that(paused.wait(5)).is_true()
    # The paused breaker's guard now looks abandoned by age alone; it must
    # still never be taken from it.
    guard = lock.with_name("selection.yaml.lock.guard")
    os.utime(guard, (stale, stale))
    release_owner.set()
    threads.append(threading.Thread(target=successor))
    threads[2].start()
    successor_in.wait(0.5)
    resume.set()
    for thread in threads:
        thread.join(10)
    assert_that(peak[0]).is_equal_to(1)


def test_a_held_guard_fails_closed_and_names_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A guard is never taken over by age; waiting runs out with its path."""
    from ai_skills_engine.install import profile as module

    monkeypatch.setattr(module, "LOCK_WAIT_SECONDS", 0.2)
    path = tmp_path / "selection.yaml"
    guard = path.with_name("selection.yaml.lock.guard")
    guard.write_text("crashed\n")
    stale = time.time() - 3600
    os.utime(guard, (stale, stale))
    with (
        pytest.raises(InstallError, match="selection.yaml.lock.guard"),
        module.profile_lock(path),
    ):
        pass
    assert_that(guard.read_text()).is_equal_to("crashed\n")
