"""Check the seven release archives and the trusted publication boundary."""

import io
import json
import os
import subprocess  # nosec B404 - fixed repository script with a local npm stub
import tarfile
from pathlib import Path

import pytest
from assertpy import assert_that

from ai_skills_engine.publish.catalog import TARGETS

SCRIPT = (
    Path(__file__).resolve().parents[1] / "scripts/ci/npm/publish_ai_skills_package.sh"
)
BASE = "@lgtm-hq/ai-skills"
REGISTRY = "https://mirror.example/catalog"
VERSION = "1.2.3"


def _pack(path: Path, **fields: object) -> None:
    """Create a small npm archive containing just the manifest."""
    data = json.dumps({"version": VERSION, **fields}).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))


@pytest.fixture
def release(tmp_path: Path) -> Path:
    """Stage a complete generation and a local recording npm client."""
    output = tmp_path / "dist/publish"
    files = output / "file"
    files.mkdir(parents=True)
    _pack(
        output / "catalog.tgz",
        name=BASE + "-artifacts",
        aiSkills={"packages": {"test/tools": "sha256:" + "a" * 64}},
    )
    for target in TARGETS:
        _pack(files / f"ai-skills-{target}.tgz", name=f"{BASE}-{target}")
    _pack(
        files / "launcher.tgz",
        name=BASE,
        dependencies={BASE + "-artifacts": VERSION},
        optionalDependencies={f"{BASE}-{target}": VERSION for target in TARGETS},
    )
    stub = tmp_path / "npm"
    stub.write_text('#!/bin/sh\necho "$@" >> calls\n')
    stub.chmod(0o755)
    return tmp_path


def _run(root: Path, *, live: bool) -> int:
    """Execute the publisher in a synthetic checkout without registry access."""
    return subprocess.run(  # nosec B603 - repository script and local test stub
        [str(SCRIPT)],
        cwd=root,
        env={
            "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
            "LIVE": "1" if live else "0",
            "NPM_REGISTRY": REGISTRY,
            "NPM_DIST_TAG": "next",
            "TAG": "v" + VERSION,
        },
        timeout=30,
        check=False,
    ).returncode


def test_dry_run_checks_archives_without_registry_access(release: Path) -> None:
    """A dry run never needs npm or a registry, even for published versions."""
    assert_that(_run(release, live=False)).is_zero()
    assert_that((release / "calls").exists()).is_false()


def test_publish_uses_provenance_and_orders_dependencies(release: Path) -> None:
    """Publish to the configured registry, launcher last."""
    assert_that(_run(release, live=True)).is_zero()
    calls = (release / "calls").read_text().splitlines()
    assert_that(calls).is_length(7)
    assert_that(calls[0]).contains("catalog.tgz")
    assert_that(calls[-1]).contains("launcher.tgz")
    for call in calls:
        assert_that(call).starts_with("publish ").contains(
            "--provenance", "--ignore-scripts", "--tag next", "--registry " + REGISTRY
        )


@pytest.mark.parametrize("file", ["catalog.tgz", "file/launcher.tgz"])
def test_failed_preflight_publishes_nothing(release: Path, file: str) -> None:
    """Even a malformed final archive blocks the first registry write."""
    _pack(release / "dist/publish" / file, name=BASE, scripts={"install": "exit 0"})
    assert_that(_run(release, live=True)).is_not_zero()
    assert_that((release / "calls").exists()).is_false()
