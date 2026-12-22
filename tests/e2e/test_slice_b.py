"""End-to-end proof of two-hop origin denial and safe vendor repins."""

import difflib
import json
import shutil
from pathlib import Path

import pytest
from assertpy import assert_that
from gateway import runtime, sk
from slice_b import (
    BETA,
    BRAVO,
    FIXTURES,
    MANIFEST,
    ZETA,
    X,
    Y,
    Z,
    commit,
    downstream,
    git,
    pin,
    publish,
    repository,
    roots,
    run,
)

from ai_skills_engine.install.profile import load_profile
from ai_skills_engine.manifest.edit import dump_document
from ai_skills_engine.manifest.load import read_document
from ai_skills_engine.vendors import repin

EXPECTED = FIXTURES / "expected"
OWN = "fx-relay/bundle:skill/fx-own"
PLUS = "fx-relay/bundle:skill/fx-alpha-plus"
HELPER = "fx-relay/bundle:resource/helper"


def golden(name: str, actual: str) -> None:
    """Show the exact reviewable change, including the final newline."""
    expected = (EXPECTED / name).read_text()
    if actual != expected:
        pytest.fail(
            "".join(
                difflib.unified_diff(
                    expected.splitlines(True),
                    actual.splitlines(True),
                    fromfile=name,
                    tofile="actual",
                )
            ),
            pytrace=False,
        )


def selected(c: Path) -> dict[str, list[str]]:
    """Read the built catalog, independently of the plan and lock."""
    packages = json.loads((c / "dist/artifacts/index.json").read_text())["packages"]
    return {
        kind: sorted(item["id"] for package in packages for item in package[kind])
        for kind in ("capabilities", "resources")
    }


def test_publication(published: Path) -> None:
    """Check all four locks, complete explain trace and the kept payload."""
    c = downstream(published)
    publish(c)
    golden("explain-c.txt", run(c, "plan", *roots(c)))
    for repo in (X, Y, Z, "consumer"):
        golden(repo + ".lock", (c.parent / repo / "ai-skills.lock").read_text())
    golden("selected.json", json.dumps(selected(c), indent=2) + "\n")
    assert_that(selected(c)).is_equal_to({"capabilities": [OWN], "resources": []})


def test_gateway(published: Path) -> None:
    """The launcher installs Z under org policy independently of C's build."""
    c = downstream(published)
    publish(c)
    root = c.parent
    env = runtime(root)
    result = sk(
        root,
        env,
        "install",
        "--global",
        "-a",
        "codex",
        "-y",
        "--artifacts",
        str(root / Z / "dist/artifacts"),
        "--exclude",
        f"capability:{ZETA}",
    )
    assert_that(result["kept"]).is_equal_to(selected(c))
    assert_that(sk(root, env, "update", "--global")["kept"]).is_equal_to(selected(c))


def test_denied_helper(published: Path) -> None:
    """A kept root cannot be delivered without its denied resource."""
    path = published / MANIFEST
    doc = read_document(path)
    doc["packages"][0]["capabilities"][0]["resources"] = [HELPER]
    path.write_text(dump_document(doc))
    c = downstream(published)
    trace = run(c, "plan", *roots(c), status=1)
    assert_that(trace).contains(f"{OWN} -> {HELPER}", "github.com/fixture/fx-upstream")
    golden("explain-resource.txt", trace)


def claim(key: str) -> dict[str, object]:
    """Claim authorship of the capability document only."""
    return {
        "capability": key,
        "path": "SKILL.md",
        "independentlyAuthored": True,
        "reason": "Written independently for this fixture.",
    }


def test_hub_cannot_erase_lineage(published: Path) -> None:
    """A descriptive override on Z cannot drop the authenticated X hop."""
    z = repository(published.parent, Z)
    doc = read_document(z / MANIFEST)
    doc["overrides"] = {"attestations": [claim(PLUS)]}
    (z / MANIFEST).write_text(dump_document(doc))
    pin(z, published, commit(published, "Publish relay"))
    assert_that(run(z, "plan", *roots(z), status=1)).contains(
        "attestation-conflicts-lineage"
    )
    # Even if the invalid hub is committed, C still applies its own veto.
    c = repository(z.parent, "consumer")
    pin(c, z, commit(z, "Claim independent authorship"), exclude=[ZETA])
    trace = run(c, "plan", *roots(c))
    assert_that(trace).contains(f"{PLUS} denied", "fx-upstream/tools:skill/fx-alpha")
    publish(c)
    assert_that(selected(c)["capabilities"]).is_equal_to([OWN])


def test_sneaky(published: Path) -> None:
    """Strict validation compares even filtered-out files at the full pin."""
    root = published.parent
    sneaky = shutil.copytree(
        published,
        root / "fx-relay-sneaky",
        ignore=shutil.ignore_patterns("dist", "ai-skills.lock"),
    )
    gamma = "skills/fx-gamma"
    shutil.copytree(root / X / gamma, sneaky / gamma)
    path = sneaky / MANIFEST
    doc = read_document(path)
    doc["publisher"]["repo"] = f"fixture/{sneaky.name}"
    index = sneaky / "ai-skills.lineage.json"
    records = json.loads(index.read_text())
    for record in records:
        record["lineage"][-1]["origin"] = f"github.com/fixture/{sneaky.name}"
    index.write_text(json.dumps(records))
    doc["packages"][0]["capabilities"].append({"id": "fx-gamma", "path": gamma})
    path.write_text(dump_document(doc))
    commit(sneaky, "Copy unselected skill")
    error = run(sneaky, "validate", "--strict", *roots(sneaky), status=1)
    assert_that(error).contains("provenance.missing-lineage", "fx-gamma", "SKILL.md")
    doc["overrides"]["attestations"] = [claim("fx-relay/bundle:skill/fx-gamma")]
    path.write_text(dump_document(doc))
    sha = commit(sneaky, "Claim independent authorship")
    c = repository(root, "consumer")
    pin(c, sneaky, sha)
    args = ("validate", "--strict", *roots(c))
    doc = read_document(c / MANIFEST)
    for accept in (False, True):
        doc["policy"] = {"provenance": {"mode": "strict", "acceptAttestations": accept}}
        (c / MANIFEST).write_text(dump_document(doc))
        result = run(c, *args, status=int(not accept))
        if not accept:
            assert_that(result).contains("provenance.missing-lineage", "fx-gamma")
        else:
            assert_that(result).does_not_contain("provenance.missing-lineage")


def test_repins(published: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Path moves preserve selection. Identity changes need an explicit migration."""
    y = published
    root = y.parent
    x = root / X
    manifest = x / MANIFEST
    # X is denied in C. A second, isolated profile permits it so we can
    # observe the actual migrated destination across both publications.
    home = root / "alias-home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("AI_SKILLS_POLICY", raising=False)
    profile = home / ".config/ai-skills/selection.yaml"
    alias = ".codex/skills/fx-stable/SKILL.md"
    run(
        root,
        "install",
        "--global",
        "--artifacts",
        str(y / "dist/artifacts"),
        "--bundle",
        "fx-upstream/tools",
        "-a",
        "codex",
        "-y",
    )
    original = load_profile(profile).receipts["fx-upstream/tools"]["paths"]
    assert_that(original).contains_key(alias)
    body = root / "body.md"
    args = ("repin", "--vendor", X, "--summary-path", str(body))
    monkeypatch.setattr(
        repin,
        "resolve_upstream_sha",
        lambda *, vendor: git(x, "rev-parse", "HEAD").decode().strip(),
    )
    (x / "skills/fx-gamma").rename(x / "skills/fx-gamma-v2")
    manifest.write_text(
        manifest.read_text().replace("skills/fx-gamma", "skills/fx-gamma-v2")
    )
    commit(x, "c2")
    index = y / "ai-skills.lineage.json"
    baseline = index.read_bytes()
    run(y, *args, "--no-manifest-rewrite", status=1)
    assert_that(body.read_text()).contains("Publication edit required")
    assert_that(index.read_bytes()).is_equal_to(baseline)
    run(y, *args)
    golden("repin-c2.md", body.read_text())
    assert_that(body.read_text()).contains(
        "### Capabilities\n\nNone.", "skills/fx-gamma-v2"
    ).does_not_contain("**major**")
    run(y, "build")
    c = downstream(y)
    consumer = read_document(c / MANIFEST)
    consumer["overrides"] = {
        "collisions": [{"capability": OWN, "action": "rename", "name": "fx-local"}]
    }
    (c / MANIFEST).write_text(dump_document(consumer))
    publish(c)
    consumer_profile = root / "consumer-home/.config/ai-skills/selection.yaml"
    consumer_alias = ".codex/skills/fx-local/SKILL.md"
    with monkeypatch.context() as policy:
        policy.setenv("HOME", str(root / "consumer-home"))
        policy.setenv("AI_SKILLS_POLICY", str(FIXTURES / "policy.yaml"))
        run(
            c,
            "install",
            "--global",
            "--artifacts",
            str(c / "dist/artifacts"),
            "-a",
            "codex",
            "-y",
        )
    receipt = load_profile(consumer_profile).receipts["fx-relay/bundle"]["paths"]
    assert_that(list(receipt)).is_equal_to([consumer_alias])
    assert_that(selected(c)["capabilities"]).is_equal_to([OWN])
    assert_that(run(c, "plan", *roots(c))).contains(
        f"{PLUS} denied", "fx-relay/bundle:skill/fx-beta denied"
    )
    manifest.write_text(manifest.read_text().replace("id: fx-beta", "id: fx-bravo"))
    commit(x, "c3")
    paths = [
        y / name for name in (MANIFEST, "ai-skills.lock", "ai-skills.lineage.json")
    ]
    before = [path.read_bytes() for path in paths]
    run(y, *args, status=1)
    assert_that(body.read_text()).contains(f"Dead selector include: '{BETA}'")
    golden("repin-c3-failed.md", body.read_text())
    assert_that([path.read_bytes() for path in paths]).is_equal_to(before)
    doc = read_document(y / MANIFEST)
    doc["overrides"]["migrations"] = [{"from": BETA, "to": BRAVO}]
    (y / MANIFEST).write_text(dump_document(doc))
    run(y, *args)
    golden("repin-c3.md", body.read_text())
    assert_that(body.read_text()).contains("Level: **major**")
    assert_that(read_document(y / MANIFEST)["vendors"][0]["include"]).contains(
        BRAVO
    ).does_not_contain(BETA)
    run(y, "build")
    c = downstream(y)
    publish(c)
    assert_that(selected(c)["capabilities"]).is_equal_to([OWN])
    with monkeypatch.context() as policy:
        policy.setenv("HOME", str(root / "consumer-home"))
        policy.setenv("AI_SKILLS_POLICY", str(FIXTURES / "policy.yaml"))
        run(c, "update", "--global")
    assert_that(
        load_profile(consumer_profile).receipts["fx-relay/bundle"]["paths"]
    ).is_equal_to(receipt)
    run(root, "update", "--global")
    current = load_profile(profile).receipts["fx-upstream/tools"]["paths"]
    assert_that(current).is_equal_to(original)
    assert_that((home / alias).is_file()).is_true()


def test_changed_input_requires_new_lineage(published: Path) -> None:
    """Never carry an old declaration forward over a changed source digest."""
    x = published.parent / X
    (x / "_shared/helper/guide.txt").write_text("Revised helper.\n")
    sha = commit(x, "Change helper")
    paths = [
        published / name
        for name in (MANIFEST, "ai-skills.lock", "ai-skills.lineage.json")
    ]
    before = [path.read_bytes() for path in paths]
    error = run(published, "repin", "--vendor", X, "--revision", sha, status=1)
    assert_that(error).contains(
        "Refresh ai-skills.lineage.json", "fx-upstream/tools:resource/helper"
    )
    assert_that([path.read_bytes() for path in paths]).is_equal_to(before)


def test_strict_repin_reruns_against_baseline(published: Path) -> None:
    """Compare the original ancestry even after the first repin advances it."""
    manifest = published / MANIFEST
    doc = read_document(manifest)
    doc["policy"] = {"provenance": {"mode": "strict"}}
    manifest.write_text(dump_document(doc))
    base = commit(published, "Require strict provenance")
    x = published.parent / X
    (x / "README.md").write_text("No payload changes.\n")
    revision = commit(x, "Update documentation")
    summary = published.parent / "summary.md"
    args = ("repin", "--vendor", X, "--summary-path", str(summary))
    index = published / "ai-skills.lineage.json"
    index.chmod(0o600)
    mode = index.stat().st_mode
    run(published, *args, "--revision", revision)
    assert_that(index.stat().st_mode).is_equal_to(mode)
    assert_that(index.read_text()).contains(revision)
    paths = (manifest, published / "ai-skills.lock", index, summary)
    before = [path.read_bytes() for path in paths]
    run(published, *args, "--keep-sha", "--baseline-ref", base)
    assert_that(index.stat().st_mode).is_equal_to(mode)
    assert_that([path.read_bytes() for path in paths]).is_equal_to(before)
