"""Publish real offline Git snapshots through the engine for pytest and Bun."""

import io
import json
import os
import shutil
import subprocess  # nosec B404 - isolated fixture Git repositories only
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Any

import pytest
from assertpy import assert_that

from ai_skills_engine import artifact, cli
from ai_skills_engine.bake import vendor_plugins
from ai_skills_engine.inventory.payload import payload_files, tree_digest
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.registry.vendor import Vendor
from ai_skills_engine.source_cache import extract_canonical
from ai_skills_engine.vendors import repin

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/slice-b"
X, Y, Z = "fx-upstream", "fx-relay", "fx-hub"
BETA = "fx-upstream/tools:skill/fx-beta"
BRAVO = "fx-upstream/tools:skill/fx-bravo"
ZETA = "fx-hub/kit:skill/fx-zeta"
MANIFEST = "ai-skills.yaml"


def run(root: Path, *args: str, status: int = 0) -> str:
    """Run the checkout CLI in process and preserve diagnostics on failure."""
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["--repo-root", str(root), *args])
    assert_that(code).described_as(
        f"{args}\n{out.getvalue()}{err.getvalue()}"
    ).is_equal_to(status)
    return out.getvalue()


def git(root: Path, *args: str) -> bytes:
    """Keep signing, attributes, hooks and user identity out of fixture history."""
    env = {
        "PATH": os.environ["PATH"],
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ALLOW_PROTOCOL": "file",
        "HOME": str(root.parent),
    }
    for role in ("AUTHOR", "COMMITTER"):
        env[f"GIT_{role}_NAME"] = "Fixture"
        env[f"GIT_{role}_EMAIL"] = "fixture@example.invalid"
        env[f"GIT_{role}_DATE"] = "2001-01-01T00:00:00+0000"
    return subprocess.check_output(  # nosec B603 B607 - controlled local commands
        ["git", "-c", "core.autocrlf=false", *args], cwd=root, env=env
    )


def repository(root: Path, name: str) -> Path:
    """Create a writable repository from the checked-in author inputs."""
    path = shutil.copytree(FIXTURES / name, root / name)
    git(path, "init", "-q", "--object-format=sha1", "-b", "main")
    return path


def commit(repo: Path, message: str) -> str:
    """Commit only source inputs, leaving generated locks and artifacts out."""
    git(repo, "add", "-A", "--", ".", ":!ai-skills.lock", ":!dist")
    git(repo, "commit", "-qm", message)
    revision = git(repo, "rev-parse", "HEAD").decode().strip()
    extract_canonical(
        data=git(repo, "archive", revision), dest=repo.parent / "pins" / revision
    )
    return revision


def blocked(*args: object, **kwargs: object) -> None:
    """Abort on network or forge access, even if a caller handles OSError."""
    raise AssertionError("network access in offline publication")


def offline(root: Path, patch: pytest.MonkeyPatch) -> None:
    """Serve Git archives by exact pin, sharing only a test-local source cache."""
    patch.setenv("GIT_ALLOW_PROTOCOL", "file")
    patch.setenv("AI_SKILLS_CACHE", str(root / "cache"))
    patch.setattr("socket.socket.connect", blocked)
    patch.setattr("socket.socket.connect_ex", blocked)
    patch.setattr("socket.getaddrinfo", blocked)
    patch.setattr(repin, "_github_json", blocked)
    # Keep release bumps from changing all artifact and lock goldens.
    patch.setattr(artifact, "installed_engine_version", lambda: "1.0.0")

    def fetch(*, vendor: Vendor, dest: Path) -> dict[str, str]:
        """Supply the exact committed tree, never the current working tree."""
        tree = root / "pins" / vendor.sha
        assert_that(read_document(tree / MANIFEST)["publisher"]["repo"]).is_equal_to(
            vendor.repo
        )
        shutil.copytree(tree, dest)
        return {}

    patch.setattr(vendor_plugins, "_fetch_vendor_tree", fetch)


def pin(repo: Path, vendor: Path, sha: str, **filters: list[str]) -> None:
    """Advance the single import in a downstream publisher or consumer."""
    doc = read_document(repo / MANIFEST)
    doc["vendors"] = [
        {"id": vendor.name, "repo": f"fixture/{vendor.name}", "sha": sha, **filters}
    ]
    (repo / MANIFEST).write_text(dump_document(doc))


def hop(repo: Path, key: str, path: str, revision: str | None) -> dict[str, Any]:
    """Describe actual source bytes at one publication boundary."""
    return {
        "id": key,
        "path": path,
        "origin": f"github.com/fixture/{repo.name}",
        "publisher": repo.name,
        "rev": revision,
        "treeDigest": "sha256:" + tree_digest(payload_files(repo / path)),
    }


def derive(x: Path, y: Path, sha: str) -> None:
    """Edit Alpha and carry Beta and the helper into the relay bundle."""
    doc = read_document(y / MANIFEST)
    caps = doc["packages"][0]["capabilities"]
    records = []
    for source, target in (
        ("fx-alpha", "fx-alpha-plus"),
        ("fx-beta", "fx-beta"),
        ("helper", "helper"),
    ):
        resource = source == "helper"
        role, base = ("resource", "_shared") if resource else ("skill", "skills")
        old, new = f"{base}/{source}", f"{base}/{target}"
        shutil.copytree(x / old, y / new)
        src = hop(x, f"{X}/tools:{role}/{source}", old, sha)
        if source == "fx-alpha":
            skill = y / new / "SKILL.md"
            skill.write_text(
                skill.read_text().replace(source, target)
                + "\nRun the relay checks too.\n"
            )
            caps.append(
                {
                    "id": target,
                    "path": new,
                    "resources": ["fx-relay/bundle:resource/helper"],
                }
            )
        elif resource:
            doc["packages"][0]["resources"] = [{"id": target, "path": new}]
        else:
            caps.append(
                {
                    "id": target,
                    "path": new,
                    "requires": ["fx-relay/bundle:skill/fx-alpha-plus"],
                }
            )
        dst = hop(y, f"{Y}/bundle:{role}/{target}", new, None)
        if source != target:
            dst.update(renamedFrom=src["id"], transforms=["frontmatter-name", "edit"])
        records.append({"id": dst["id"], "lineage": [src, dst]})
    doc["overrides"] = {
        "collisions": [{"capability": BETA, "action": "rename", "name": "fx-stable"}]
    }
    (y / MANIFEST).write_text(dump_document(doc))
    (y / "ai-skills.lineage.json").write_text(json.dumps(records, sort_keys=True))


def publish(repo: Path) -> None:
    """Resolve the lock once and compare two independent offline builds."""
    run(repo, "lock")
    output = repo / "dist/artifacts"
    run(repo, "build")
    first = {p.name: p.read_bytes() for p in output.iterdir()}
    shutil.rmtree(output)
    run(repo, "build")
    assert_that({p.name: p.read_bytes() for p in output.iterdir()}).is_equal_to(first)


def relay(root: Path) -> Path:
    """Publish X and import only the requested capabilities through add."""
    x = repository(root, X)
    sha = commit(x, "c1")
    run(x, "validate", "--strict")
    publish(x)
    y = repository(root, Y)
    run(
        y,
        "add",
        f"fixture/{X}@{sha}",
        "--include",
        "fx-upstream/tools:skill/fx-alpha",
        "--include",
        BETA,
    )
    derive(x, y, sha)
    publish(y)
    return y


def downstream(y: Path) -> Path:
    """Publish the current relay revision through Z and pin it in C."""
    root = y.parent
    z = root / Z
    if not z.exists():
        repository(root, Z)
    pin(z, y, commit(y, "Publish relay"))
    publish(z)
    c = root / "consumer"
    if not c.exists():
        repository(root, "consumer")
    pin(c, z, commit(z, "Publish hub"), exclude=[ZETA])
    commit(c, "Pin hub")
    return c


def roots(repo: Path) -> list[str]:
    """Resolve the single-import chain to pristine snapshots for plan/validate."""
    arguments = []
    aliases: list[str] = []
    tree = repo
    while vendors := read_document(tree / MANIFEST).get("vendors"):
        (vendor,) = vendors
        aliases.append(vendor["id"])
        tree = repo.parent / "pins" / vendor["sha"]
        arguments.extend(["--vendor-root", f"{'/'.join(aliases)}={tree}"])
    return arguments
