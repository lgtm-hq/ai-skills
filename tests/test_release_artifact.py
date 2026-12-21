"""Release workflow and sidecar publication against an isolated fake GitHub CLI."""

import base64
import hashlib
import json
import os
import shutil
import subprocess  # nosec B404 - fixed local workflow helper
from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

ROOT = Path(__file__).resolve().parents[1]


def test_artifact_workflow_builds_and_attests_one_generation() -> None:
    """The release tag, attestation action and upload use the same build."""
    workflows = ROOT / ".github/workflows"
    workflow = yaml.safe_load((workflows / "release-artifact.yml").read_text())
    job = workflow["jobs"]["artifacts"]
    assert_that(job["permissions"]).is_equal_to(
        {"contents": "write", "attestations": "write", "id-token": "write"}
    )
    assert_that(job["if"]).contains("refs/tags/", "inputs.tag")
    steps = job["steps"]
    for step in steps:
        if "uses" in step:
            assert_that(step["uses"]).matches(r"^.+@[0-9a-f]{40}$")
    named = {step["name"]: step for step in steps}
    hardening = named["Harden runner"]["with"]
    assert_that(hardening["egress-policy"]).is_equal_to("block")
    sbom = yaml.safe_load((workflows / "release-sbom.yml").read_text())
    endpoints = sbom["jobs"]["sbom"]["with"]["allowed-endpoints"]
    for endpoint in endpoints.split():
        if "sigstore" in endpoint:
            assert_that(hardening["allowed-endpoints"].split()).contains(endpoint)
    build = named["Build once and verify committed digests"]
    sign = next(step for step in steps if step.get("id") == "provenance")
    publish = named["Verify and attach immutable assets"]
    budget = next(
        step for step in steps if "check_payload_budget.py" in step.get("run", "")
    )
    assert_that(steps.index(build)).is_less_than(steps.index(budget))
    assert_that(steps.index(named["Assemble release subjects"])).is_less_than(
        steps.index(budget)
    )
    assert_that(steps.index(budget)).is_less_than(steps.index(sign))
    assert_that(budget["run"]).ends_with("check_payload_budget.py dist/artifacts")
    compatibility = workflow["jobs"]["compatibility"]
    assert_that(compatibility["steps"][-1]["run"]).contains(
        "test-distribution.ts", "--https"
    )
    assert_that(steps.index(sign)).is_less_than(steps.index(publish))
    assert_that(build["run"]).is_equal_to("bash scripts/ci/release_artifact.sh build")
    assert_that(sign["uses"]).starts_with("actions/attest-build-provenance@")
    assert_that(sign["with"]["subject-path"].splitlines()).contains(
        "dist/artifacts/*.tar", "dist/artifacts/*.tgz", "dist/artifacts/index.json"
    )
    assert_that(publish["env"]["BUNDLE"]).contains(
        f"steps.{sign['id']}.outputs.bundle-path"
    )
    assert_that(publish["run"]).is_equal_to(
        "bash scripts/ci/release_artifact.sh upload"
    )
    script = (ROOT / "scripts/ci/release_artifact.sh").read_text()
    assert_that(script.count("uv run ai-skills-engine build")).is_equal_to(1)
    assert_that(script).contains("lock --check --inputs-only")
    npm = (workflows / "publish-npm.yml").read_text()
    assert_that(npm).does_not_contain("ai-skills-engine build")
    npm_steps = yaml.safe_load(npm)["jobs"]["publish"]["steps"]
    refresh = next(step for step in npm_steps if "refresh-root" in step.get("run", ""))
    assert_that(refresh["env"]["GH_TOKEN"]).is_equal_to("${{ github.token }}")
    runner = next(step for step in npm_steps if step["name"] == "Harden runner")
    assert_that(runner["with"]["allowed-endpoints"].split()).contains(
        "tuf-repo-cdn.sigstore.dev:443",
        "sigstore-tuf-root.storage.googleapis.com:443",
        "tuf-repo.github.com:443",
    )


@pytest.fixture
def generation(tmp_path: Path) -> Path:
    """Stage two packages with their own checksums and a shared subject list.

    Args:
        tmp_path: Isolated release directory.

    Returns:
        Working directory of the fake release.
    """
    artifacts = tmp_path / "dist/artifacts"
    artifacts.mkdir(parents=True)
    packages, subjects = [], []
    for package in ("one", "two"):
        name = f"fixture--{package}.tar"
        tar = artifacts / name
        tar.write_text(package)
        digest = hashlib.sha256(tar.read_bytes()).hexdigest()
        (artifacts / f"{name}.sha256").write_text(f"{digest}  {name}\n")
        packages.append(
            {"id": f"fixture/{package}", "artifactDigest": f"sha256:{digest}"}
        )
        subjects.append({"name": name, "digest": {"sha256": digest}})
    (artifacts / "index.json").write_text(
        json.dumps({"packages": [{"id": p["id"]} for p in packages]})
    )
    (tmp_path / "ai-skills.lock").write_text(json.dumps({"packages": packages}))
    payload = base64.b64encode(json.dumps({"subject": subjects}).encode()).decode()
    (tmp_path / "bundle").write_text(json.dumps({"dsseEnvelope": {"payload": payload}}))
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/upload-release-asset.sh", tmp_path / "scripts")
    fake = tmp_path / "gh"
    fake.write_text(
        '#!/bin/sh\nif [ "$1 $2" = "attestation verify" ]; then\n'
        '  [ "$8" = "--signer-workflow" ] &&\n'
        '  [ "$9" = "fixture/skills/.github/workflows/release-artifact.yml" ] &&\n'
        '  [ "${10} ${11}" = "--source-ref refs/tags/v1" ]\n  exit $?\nfi\n'
        'if [ "$*" = "release view v1 --json assets" ]; then\n'
        "  echo view >> views\n"
        "  find published -type f | jq -Rn "
        """'{assets: [inputs | {name: split("/")[-1]}]}'\n  exit $?\nfi\n"""
        '[ "$#" = 4 ] && [ "$1 $2 $3" = "release upload v1" ] || exit 1\n'
        'echo "$4" >> calls\n[ ! -e "published/${4##*/}" ] || exit 2\n'
        'cp "$4" published/\n'
    )
    fake.chmod(0o755)
    (tmp_path / "published").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    "damage",
    [
        "none",
        "tar",
        "checksum",
        "lock",
        "subject",
        "missing-index",
        "malformed-index",
        "mismatched-index",
        "later-asset",
    ],
)
def test_verify_before_upload_and_never_clobber(generation: Path, damage: str) -> None:
    """Even a bad final package prevents the first upload. Retries cannot replace."""
    files = generation / "dist/artifacts"
    tar = files / "fixture--two.tar"
    if damage == "tar":
        tar.write_text("changed")
    if damage == "checksum":
        tar.with_suffix(".tar.sha256").write_text("wrong")
    if damage == "lock":
        (generation / "ai-skills.lock").write_text('{"packages":[]}')
    if damage == "subject":
        (generation / "bundle").write_text("{}")
    if damage == "missing-index":
        (files / "index.json").unlink()
    if damage == "malformed-index":
        (files / "index.json").write_text("{bad json")
    if damage == "mismatched-index":
        (files / "index.json").write_text('{"packages":[{"id":"fixture/one"}]}')
    if damage == "later-asset":
        (generation / "published/fixture--two.tar.sigstore.json").write_text("prior")

    def upload() -> int:
        """Run the actual release publication helper with a fake gh."""
        return subprocess.run(  # nosec B603 - trusted script and fixed argv
            [
                str(shutil.which("bash")),
                str(ROOT / "scripts/ci/release_artifact.sh"),
                "upload",
            ],
            cwd=generation,
            env={
                "PATH": f"{generation}{os.pathsep}{os.environ['PATH']}",
                "TAG": "v1",
                "GITHUB_REPOSITORY": "fixture/skills",
                "BUNDLE": "bundle",
            },
            check=False,
            timeout=30,
        ).returncode

    if damage != "none":
        assert_that(upload()).is_not_zero()
        assert_that((generation / "calls").exists()).is_false()
        if damage == "later-asset":
            assert_that((generation / "views").read_text()).is_equal_to("view\n")
        return
    assert_that(upload()).is_zero()
    assert_that((generation / "views").read_text()).is_equal_to("view\n")
    assert_that((generation / "calls").read_text().splitlines()[-1]).ends_with(
        "/index.json"
    )
    published = generation / "published"
    assert_that(sorted(item.name for item in published.iterdir())).is_equal_to(
        sorted(item.name for item in files.iterdir())
    ).is_length(7)
    for bundle in published.glob("*.sigstore.json"):
        assert_that(bundle.read_bytes()).is_equal_to(
            (generation / "bundle").read_bytes()
        )
    assert_that(upload()).is_not_zero()
