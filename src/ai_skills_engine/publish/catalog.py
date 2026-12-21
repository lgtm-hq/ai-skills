"""Verify release subjects, then project the same files into each transport."""

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from ai_skills_engine import envelopes
from ai_skills_engine.install.artifact_index import artifact_name, load_catalog
from ai_skills_engine.install.attestation import publisher_origin, verify_subject
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.filter import filter_inventory
from ai_skills_engine.install.inventory import merge_indexes
from ai_skills_engine.install.payload import skills
from ai_skills_engine.install.policy import Policy, load_policy
from ai_skills_engine.install.profile import default_path, load_profile
from ai_skills_engine.install.selectors import DenyRule
from ai_skills_engine.install.transport import ARTIFACTS, VERSION
from ai_skills_engine.install.verify import (
    Pins,
    VerifiedPackage,
    read_lock_pins,
    verify_packages,
)

TARGETS = ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64")
PAYLOADS = ("launcher.tgz", *(f"ai-skills-{target}.tgz" for target in TARGETS))
COMMON = ("index.json", "NOTICE.md", "LICENSE", "ai-skills.yaml")
SUFFIXES = ("", ".sha256", ".sigstore.json")


def _marketplace(
    directory: Path,
    index: dict[str, Any],
    packages: tuple[VerifiedPackage, ...],
    policy: Policy,
) -> tuple[dict[str, bytes], set[str]]:
    """Render only the kept trees and their matching built-layout envelopes."""
    profile = load_profile(default_path(env=os.environ, home=Path.home()))
    filtered = filter_inventory(
        merge_indexes(item.index for item in packages),
        excludes=profile.exclude,
        denies=[DenyRule(origin=origin, source="profile") for origin in profile.deny],
        policy=policy,
    )
    kept = frozenset(filtered.capabilities)
    presentations = []
    executables: set[str] = set()
    trees: dict[str, bytes] = {}
    for package in packages:
        author, plugin = package.id.split("/")
        presentations.append(
            envelopes.PackageEnvelope(
                package=package.id,
                plugin=plugin,
                display_name=plugin,
                description=f"Skills from {package.id}",
                plugin_description=f"Skills from {package.id}",
                author=author,
            )
        )
        for key, path, data, mode in skills(directory, package, kept):
            if key.partition(":")[0] == package.id:
                name = f"plugins/{plugin}/skills/{path}"
                trees[name] = data
                if mode == 0o755:
                    executables.add(name)
    manifests = envelopes.generate(
        index=index,
        keep=kept,
        hosts=envelopes.ALL_HOSTS,
        marketplace=envelopes.Marketplace(
            name="ai-skills",
            owner="lgtm-hq",
            description="AI skills",
            version=index["engineVersion"],
            notice="Generated from verified release artifacts",
            layout=envelopes.Layout.BUILT,
            plugin_root="plugins/",
        ),
        packages=presentations,
    )
    return trees | manifests, executables


def _digest(path: Path) -> str:
    """Hash a regular release file without loading runtime archives into memory."""
    if path.is_symlink() or not path.is_file():
        raise InstallError(f"missing or unsafe release asset: {path.name}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _manifest(tag: str, pins: dict[str, str]) -> bytes:
    """Describe the exact verified tar set without lifecycle code."""
    return (
        json.dumps(
            {
                "name": ARTIFACTS,
                "version": tag[1:],
                "license": "MIT",
                "repository": "git+https://github.com/lgtm-hq/ai-skills.git",
                "aiSkills": {"packages": pins},
            },
            indent=2,
        )
        + "\n"
    ).encode()


def _offline_catalog(stage: Path, manifest: bytes) -> None:
    """Include the data dependency for a local npm install without a registry."""
    with tarfile.open(stage / "catalog.tgz", "w:gz") as archive:
        info = tarfile.TarInfo("package/package.json")
        info.size = len(manifest)
        archive.addfile(info, io.BytesIO(manifest))
        for path in sorted(stage.iterdir()):
            if path.name != "catalog.tgz" and not path.name.startswith(PAYLOADS):
                archive.add(path, arcname="package/" + path.name)


def publish(
    *,
    directory: Path,
    output: Path,
    transport: str,
    tag: str,
    root: Path,
    policy: Policy,
) -> None:
    """Stage an authenticated release, atomically exposing only complete output.

    Args:
        directory: Downloaded release assets.
        output: New transport destination.
        transport: npm, git, release-asset or file.
        tag: Exact signed tag.
        root: Checkout with the reviewed lock.
        policy: Effective publishing restrictions.

    Raises:
        InstallError: For a mismatched release, lock or changed input.
    """
    if not re.fullmatch("v" + VERSION, tag) or output.exists():
        raise InstallError("expected a vVERSION tag and a new output directory")
    index = load_catalog(directory)
    ids = [record["id"] for record in index["packages"]]
    pins = read_lock_pins(root / "ai-skills.lock")
    if not ids or sorted(ids) != sorted(pins) or tag != "v" + index["engineVersion"]:
        raise InstallError("release does not match the tag and reviewed package set")
    subjects = [*COMMON, *(artifact_name(key) for key in ids), *PAYLOADS]
    checks = {
        name + suffix: _digest(directory / (name + suffix))
        for name in subjects
        for suffix in SUFFIXES
    }
    packages = verify_packages(
        directory=directory,
        packages=ids,
        pins=Pins(profile={}, lock=pins, flags={}, frozen=True),
        policy=Policy(
            (*policy.sources, ("release", {"attestation": {"required": True}})), tag=tag
        ),
    )
    origins = {publisher_origin(dict(package.index)) for package in packages}
    if len(origins) != 1:
        raise InstallError("release must have one signing origin")
    origin = origins.pop()
    for package in packages:
        embedded = next(
            record for record in package.index["packages"] if record["id"] == package.id
        )
        if (
            embedded not in index["packages"]
            or checks[artifact_name(package.id)] != package.digest[7:]
        ):
            raise InstallError(f"{package.id}: discovery index or digest mismatch")
    for name in (*COMMON, *PAYLOADS):
        verify_subject(
            path=directory / name,
            digest="sha256:" + checks[name],
            origin=origin,
            policy=policy,
            tag=tag,
        )
    generated: dict[str, bytes] = {}
    executables: set[str] = set()
    if transport == "git":
        generated, executables = _marketplace(directory, index, packages, policy)
    elif transport == "npm":
        generated["package.json"] = _manifest(tag, pins)
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent) as temp:
        stage = Path(temp) / "output"
        catalog = stage / "artifacts" if transport == "git" else stage
        catalog.mkdir(parents=True)
        for name, digest in checks.items():
            if transport in ("git", "npm") and name.startswith(PAYLOADS):
                continue
            shutil.copyfile(directory / name, catalog / name)
            if _digest(catalog / name) != digest:
                raise InstallError(f"release asset changed: {name}")
        if transport == "git":
            for name in ("NOTICE.md", "LICENSE"):
                shutil.copyfile(catalog / name, stage / name)
        if transport == "file":
            _offline_catalog(stage, _manifest(tag, pins))
            checks["catalog.tgz"] = _digest(stage / "catalog.tgz")
        if transport in ("file", "release-asset"):
            generated["SHA256SUMS"] = "".join(
                f"{digest}  {name}\n" for name, digest in sorted(checks.items())
            ).encode()
        envelopes.write_files(destination=stage, files=generated)
        for name in executables:
            (stage / name).chmod(0o755)
        stage.rename(output)


def main(argv: list[str] | None = None) -> int:
    """Publish a downloaded generation.

    Args:
        argv: Publisher arguments.

    Returns:
        Nonzero if verification or staging failed.
    """
    parser = argparse.ArgumentParser(prog="ai-skills-engine publish")
    parser.add_argument(
        "--transport", required=True, choices=["npm", "git", "file", "release-asset"]
    )
    parser.add_argument("--from-release", required=True)
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    args = parser.parse_args(argv)
    try:
        if not re.fullmatch("v" + VERSION, args.from_release):
            raise InstallError("expected vVERSION")
        path = default_path(env=os.environ, home=Path.home())
        policy = load_policy(
            repo_root=args.repo_root,
            profile_path=path,
            profile=load_profile(path).policy,
            env=os.environ,
        )
        publish(
            directory=args.assets or Path("dist/releases") / args.from_release,
            output=args.output or Path("dist/publish") / args.transport,
            transport=args.transport,
            tag=args.from_release,
            root=args.repo_root,
            policy=policy,
        )
    except (OSError, ValueError) as error:
        print(f"publish: {error}", file=sys.stderr)
        return 1
    return 0
