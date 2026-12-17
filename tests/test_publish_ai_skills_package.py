"""Check the seven release archives and the trusted publication boundary."""

import base64
import hashlib
import io
import json
import os
import subprocess  # nosec B404 - fixed repository script with a local npm stub
import sys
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
PROVENANCE = "https://slsa.dev/provenance/v1"
ARCHIVES = [
    ("dist/publish/catalog.tgz", BASE + "-artifacts"),
    *((f"dist/publish/file/ai-skills-{t}.tgz", f"{BASE}-{t}") for t in sorted(TARGETS)),
    ("dist/publish/file/launcher.tgz", BASE),
]

# A recording npm client backed by a directory: `publish` stores the record
# the registry would serve, `view` answers from it or reports E404. A
# `lookup-error` file makes every view fail; names listed in `unlisted` are
# accepted by publish but never become visible; `lag` maps names to how many
# verification views report E404 before the published record shows up. Like
# npm, a view prints nothing when the record has none of the requested fields.
NPM_STUB = """
import base64, hashlib, json, sys, tarfile
from pathlib import Path

args = sys.argv[1:]
root = Path.cwd()
with (root / "calls").open("a") as log:
    log.write(" ".join(args) + "\\n")
registry = root / "registry"
registry.mkdir(exist_ok=True)

def entry(spec):
    return registry / (spec.replace("/", "%2f") + ".json")

if args[0] == "publish":
    data = Path(args[1]).read_bytes()
    with tarfile.open(args[1]) as archive:
        manifest = json.load(archive.extractfile("package/package.json"))
    unlisted = root / "unlisted"
    if unlisted.exists() and manifest["name"] in unlisted.read_text().split():
        sys.exit(0)
    record = {
        "version": manifest["version"],
        "dist-tags": {args[args.index("--tag") + 1]: manifest["version"]},
        "dist.integrity": "sha512-"
        + base64.b64encode(hashlib.sha512(data).digest()).decode(),
        "dist.shasum": hashlib.sha1(data).hexdigest(),
    }
    if "--provenance" in args:
        record["dist.attestations.provenance.predicateType"] = "PROVENANCE_URL"
    entry(manifest["name"] + "@" + manifest["version"]).write_text(json.dumps(record))
elif args[0] == "view":
    if (root / "lookup-error").exists():
        print(json.dumps({"error": {"code": "E500", "summary": "Internal error"}}))
        sys.exit(1)
    fields, rest = [], iter(args[2:])
    for arg in rest:
        if arg == "--registry":
            next(rest)
        elif not arg.startswith("--"):
            fields.append(arg)
    path = entry(args[1])
    lag = root / "lag"
    if lag.exists() and "version" in fields:
        left = json.loads(lag.read_text())
        name = args[1].rpartition("@")[0]
        if left.get(name, 0) > 0:
            left[name] -= 1
            lag.write_text(json.dumps(left))
            path = root / "absent"
    if not path.exists():
        print(json.dumps({"error": {"code": "E404", "summary": "No match found"}}))
        sys.exit(1)
    record = json.loads(path.read_text())
    selected = {field: record[field] for field in fields if field in record}
    if selected:
        print(json.dumps(selected))
""".replace("PROVENANCE_URL", PROVENANCE)


def _pack(path: Path, **fields: object) -> None:
    """Create a small npm archive containing just the manifest."""
    data = json.dumps({"version": VERSION, **fields}).encode()
    with tarfile.open(path, "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))


def _shasum(data: bytes) -> str:
    """Return npm's legacy dist.shasum, which the registry still serves."""
    # nosemgrep: insecure-hash-algorithm-sha1 - npm's dist.shasum format, not security
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


def _seed(
    root: Path,
    name: str,
    payload: bytes,
    *,
    tag: str = "next",
    provenance: bool = True,
    dist: tuple[str, ...] = ("dist.integrity", "dist.shasum"),
) -> None:
    """Record a version as already on the registry with the given bytes."""
    digests = {
        "dist.integrity": "sha512-"
        + base64.b64encode(hashlib.sha512(payload).digest()).decode(),
        "dist.shasum": _shasum(payload),
    }
    record = {
        "version": VERSION,
        "dist-tags": {tag: VERSION},
        **{field: digests[field] for field in dist},
    }
    if provenance:
        record["dist.attestations.provenance.predicateType"] = PROVENANCE
    registry = root / "registry"
    registry.mkdir(exist_ok=True)
    spec = f"{name}@{VERSION}".replace("/", "%2f")
    (registry / f"{spec}.json").write_text(json.dumps(record))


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
    stub.write_text(f"#!{sys.executable}\n{NPM_STUB}")
    stub.chmod(0o755)
    return tmp_path


def _run(
    root: Path, *, live: bool, attempts: int = 2
) -> subprocess.CompletedProcess[str]:
    """Execute the publisher in a synthetic checkout without registry access."""
    return subprocess.run(  # nosec B603 - repository script and local test stub
        [str(SCRIPT)],
        cwd=root,
        env={
            "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
            "LIVE": "1" if live else "0",
            "NPM_REGISTRY": REGISTRY,
            "NPM_DIST_TAG": "next",
            "NPM_VERIFY_ATTEMPTS": str(attempts),
            "NPM_VERIFY_DELAY": "0",
            "TAG": "v" + VERSION,
        },
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _calls(root: Path, command: str) -> list[str]:
    """Return the recorded npm invocations of one subcommand."""
    log = root / "calls"
    lines = log.read_text().splitlines() if log.exists() else []
    return [line for line in lines if line.startswith(command + " ")]


def _published(root: Path) -> list[str]:
    """Return the archive paths passed to npm publish, in order."""
    return [line.split()[1] for line in _calls(root, "publish")]


def test_dry_run_checks_archives_without_registry_access(release: Path) -> None:
    """A dry run never needs npm or a registry, even for published versions."""
    assert_that(_run(release, live=False).returncode).is_zero()
    assert_that((release / "calls").exists()).is_false()


def test_publish_uses_provenance_and_orders_dependencies(release: Path) -> None:
    """Publish everything not yet on the registry, launcher last."""
    result = _run(release, live=True)
    assert_that(result.returncode).described_as(result.stderr).is_zero()
    assert_that(_published(release)).is_equal_to([path for path, _ in ARCHIVES])
    for call in _calls(release, "publish"):
        assert_that(call).contains(
            "--provenance", "--ignore-scripts", "--tag next", "--registry " + REGISTRY
        )
    for call in _calls(release, "view"):
        assert_that(call).contains("--registry " + REGISTRY)
    assert_that(result.stdout).contains("verified 7 packages at 1.2.3 on dist-tag next")


def test_rerun_skips_identical_packages_and_publishes_the_rest(release: Path) -> None:
    """A rerun after a partial release finishes it without republishing."""
    for path, name in ARCHIVES[:-1]:
        _seed(release, name, (release / path).read_bytes())
    result = _run(release, live=True)
    assert_that(result.returncode).described_as(result.stderr).is_zero()
    assert_that(_published(release)).is_equal_to([ARCHIVES[-1][0]])
    for _, name in ARCHIVES[:-1]:
        assert_that(result.stdout).contains(
            f"already published, identical: {name}@{VERSION}"
        )


def test_rerun_with_the_whole_set_identical_publishes_nothing(release: Path) -> None:
    """A rerun after a verification timeout only re-verifies."""
    for path, name in ARCHIVES:
        _seed(release, name, (release / path).read_bytes())
    result = _run(release, live=True)
    assert_that(result.returncode).described_as(result.stderr).is_zero()
    assert_that(_published(release)).is_empty()
    assert_that(result.stdout).contains("verified 7 packages at 1.2.3 on dist-tag next")


def test_lagging_registry_passes_once_it_catches_up(release: Path) -> None:
    """Verification retries only the packages that are not visible yet."""
    (release / "lag").write_text(json.dumps({BASE: 2, BASE + "-artifacts": 1}))
    result = _run(release, live=True, attempts=4)
    assert_that(result.returncode).described_as(result.stderr).is_zero()
    assert_that(result.stdout).contains(
        "check 1/4): " + BASE + "-artifacts " + BASE,
        "check 2/4): " + BASE + "\n",
        "verified 7 packages at 1.2.3 on dist-tag next",
    )
    views = _calls(release, "view")
    for name, count in ((BASE, 4), (BASE + "-artifacts", 3), (ARCHIVES[1][1], 2)):
        checks = [call for call in views if call.startswith(f"view {name}@")]
        assert_that(checks).described_as(name).is_length(count)


@pytest.mark.parametrize(
    ("dist", "message"),
    [
        ((), "returned no dist digests for " + BASE),
        (("dist.integrity",), "unexpected npm view output for " + BASE),
    ],
)
def test_lookup_without_digests_fails_without_publishing(
    release: Path, dist: tuple[str, ...], message: str
) -> None:
    """Only E404 means absent; a record without both digests is unknown."""
    path, name = ARCHIVES[-1]
    _seed(release, name, (release / path).read_bytes(), dist=dist)
    result = _run(release, live=True)
    assert_that(result.returncode).is_not_zero()
    assert_that(_published(release)).is_empty()
    assert_that(result.stderr).contains(message)
    if not dist:
        assert_that(result.stderr).contains(REGISTRY)


def test_different_published_package_fails_before_any_publish(
    release: Path,
) -> None:
    """Registry bytes that differ from the release stop the run, naming both."""
    path, name = ARCHIVES[3]
    _seed(release, name, b"something else")
    result = _run(release, live=True)
    assert_that(result.returncode).is_not_zero()
    assert_that(_published(release)).is_empty()
    assert_that(result.stderr).contains(
        f"{name}@{VERSION}",
        _shasum((release / path).read_bytes()),
        _shasum(b"something else"),
    )


def test_lookup_error_fails_without_publishing(release: Path) -> None:
    """An unknown registry state is never treated as not yet published."""
    (release / "lookup-error").touch()
    result = _run(release, live=True)
    assert_that(result.returncode).is_not_zero()
    assert_that(_published(release)).is_empty()
    assert_that(result.stderr).contains("registry lookup failed")


@pytest.mark.parametrize("cause", ["missing", "no-provenance", "other-tag"])
def test_incomplete_registry_set_fails_verification(release: Path, cause: str) -> None:
    """Every package must be visible on the dist-tag with provenance."""
    path, name = ARCHIVES[-1]
    if cause == "missing":
        (release / "unlisted").write_text(name)
    else:
        _seed(
            release,
            name,
            (release / path).read_bytes(),
            tag="latest" if cause == "other-tag" else "next",
            provenance=cause != "no-provenance",
        )
    result = _run(release, live=True, attempts=3)
    assert_that(result.returncode).is_not_zero()
    assert_that(result.stderr).contains("after 3 checks: " + name)
    checks = [c for c in _calls(release, "view") if c.startswith(f"view {name}@")]
    assert_that(checks).is_length(4)


@pytest.mark.parametrize("file", ["catalog.tgz", "file/launcher.tgz"])
def test_failed_preflight_publishes_nothing(release: Path, file: str) -> None:
    """Even a malformed final archive blocks the first registry write."""
    _pack(release / "dist/publish" / file, name=BASE, scripts={"install": "exit 0"})
    assert_that(_run(release, live=True).returncode).is_not_zero()
    assert_that((release / "calls").exists()).is_false()
