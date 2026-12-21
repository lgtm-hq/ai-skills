"""Managed delivery of specialists that several installed packages carry.

Each package artifact embeds the specialists its closure requires, so one
agent file can belong to several installed packages. Every containing
package claims the file on its own hosts, and it stays until the last
claim goes.
"""

from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path
from typing import Any, cast

import pytest
from artifact_helpers import bake_fixture
from assertpy import assert_that
from install_helpers import profile_path, run

from ai_skills_engine import cli
from ai_skills_engine.install.errors import InstallError
from ai_skills_engine.install.payload import role_documents
from ai_skills_engine.install.projection import project_specialist
from ai_skills_engine.install.verify import VerifiedPackage
from ai_skills_engine.manifest.edit import dump_document

pytest_plugins = ["install_helpers"]

_ALPHA = "pub/alpha"
_ZETA = "pub/zeta"
_OTHER = "pub/other"
_REVIEWER = "pub/zeta:specialist/reviewer"
_AGENT = ".cursor/agents/reviewer.md"


def _publication(*, source: Path, destination: Path, filename: str) -> Path:
    """Build alpha and zeta, which both need zeta's reviewer, beside other.

    Args:
        source: Empty directory for the publication.
        destination: Artifact output directory.
        filename: Source basename of the ``reviewer`` agent.

    Returns:
        Artifact directory.
    """
    for name in ("alpha", "zeta", "other"):
        skill = source / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: Fixture.\n---\n\n# {name}\n"
        )
    (source / "agents").mkdir()
    (source / "agents" / filename).write_text(
        "---\nname: reviewer\ndescription: Reviews.\nmodel: haiku\n---\n\n# reviewer\n"
    )
    (source / "LICENSE").write_text("MIT License\n")
    needs = {"requires": [_REVIEWER]}
    document = {
        "apiVersion": "ai-skills.dev/v1",
        "publisher": {"id": "pub", "repo": "fixture/pub"},
        "packages": [
            {
                "id": "alpha",
                "capabilities": [{"id": "alpha", "path": "skills/alpha", **needs}],
            },
            {
                "id": "zeta",
                "capabilities": [
                    {"id": "zeta", "path": "skills/zeta", **needs},
                    {
                        "id": "reviewer",
                        "path": f"agents/{filename}",
                        "role": "specialist",
                    },
                ],
            },
            {
                "id": "other",
                "capabilities": [{"id": "other", "path": "skills/other"}],
            },
        ],
        "exports": ["alpha", "zeta", "other"],
    }
    (source / "ai-skills.yaml").write_text(dump_document(document))
    bake_fixture(root=source, destination=destination)
    return destination


@pytest.fixture
def artifacts(tmp_path: Path) -> Path:
    """Build the shared-agent publication with an agent named after its ID.

    Args:
        tmp_path: Private directory.

    Returns:
        Artifact directory.
    """
    return _publication(
        source=tmp_path / "src", destination=tmp_path / "out", filename="reviewer.md"
    )


def _sk(
    capsys: pytest.CaptureFixture[str],
    command: str,
    artifacts: Path,
    *args: str,
) -> dict[str, Any]:
    """Run a managed user install or update and require success.

    Args:
        capsys: Output capture.
        command: ``install`` or ``update``.
        artifacts: Artifact directory.
        *args: Selectors and agents.

    Returns:
        The JSON report.
    """
    status, report, error = run(
        capsys, command, "--global", "--artifacts", str(artifacts), *args, "-y"
    )
    assert_that(status).described_as(error).is_zero()
    return report or {}


def _remove(bundle: str) -> None:
    """Remove one managed bundle from every host it is on.

    Args:
        bundle: Qualified package name.
    """
    assert_that(cli.main(["remove", "--global", "--bundle", bundle])).is_zero()


def _claims(home: Path) -> dict[str, list[str]]:
    """List which managed packages claim each path.

    Args:
        home: Injected home.

    Returns:
        Path to sorted claiming package IDs.
    """
    import yaml

    profile = yaml.safe_load(profile_path(home).read_text())
    claims: dict[str, list[str]] = {}
    for key, record in sorted(profile.get("receipts", {}).items()):
        for name in record.get("paths", {}):
            claims.setdefault(name, []).append(key)
    return claims


@pytest.mark.parametrize(
    "order",
    [
        pytest.param((_ZETA, _ALPHA), id="remove-zeta-first"),
        pytest.param((_ALPHA, _ZETA), id="remove-alpha-first"),
    ],
)
def test_shared_agent_stays_until_its_last_owner_is_removed(
    artifacts: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    order: tuple[str, str],
) -> None:
    """Both packages claim the agent; removing either keeps it for the other."""
    _sk(capsys, "install", artifacts, "--bundle", _ALPHA, "-a", "cursor")
    _sk(capsys, "install", artifacts, "--bundle", _ZETA, "-a", "cursor")
    _sk(capsys, "update", artifacts)
    agent = consumer / _AGENT
    assert_that(_claims(consumer)[_AGENT]).is_equal_to([_ALPHA, _ZETA])
    first, last = order

    _remove(first)

    assert_that(agent.is_file()).is_true()
    assert_that(_claims(consumer)[_AGENT]).is_equal_to([last])
    skill = last.rsplit("/", 1)[1]
    assert_that((consumer / f".cursor/skills/{skill}/SKILL.md").is_file()).is_true()

    _remove(last)

    assert_that(agent.exists()).is_false()
    assert_that(_claims(consumer)).does_not_contain_key(_AGENT)


def test_one_run_installing_both_owners_records_both_claims(
    artifacts: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A single install of both packages claims the agent for each."""
    _sk(
        capsys,
        "install",
        artifacts,
        "--bundle",
        _ALPHA,
        "--bundle",
        _ZETA,
        "-a",
        "cursor",
    )

    assert_that(_claims(consumer)[_AGENT]).is_equal_to([_ALPHA, _ZETA])
    _remove(_ZETA)
    assert_that((consumer / _AGENT).is_file()).is_true()


def test_update_keeps_shared_agent_on_each_owners_own_hosts(
    artifacts: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Alpha on Cursor and zeta on Codex: the update keeps alpha's agent."""
    _sk(capsys, "install", artifacts, "--bundle", _ALPHA, "-a", "cursor")
    _sk(capsys, "install", artifacts, "--bundle", _ZETA, "-a", "codex")
    assert_that((consumer / _AGENT).is_file()).is_true()

    report = _sk(capsys, "update", artifacts)

    assert_that((consumer / _AGENT).is_file()).is_true()
    assert_that(_claims(consumer)[_AGENT]).is_equal_to([_ALPHA])
    assert_that((consumer / ".cursor/skills/alpha/SKILL.md").is_file()).is_true()
    assert_that(report["omitted"]).is_equal_to(
        {
            "codex": {
                "pub/zeta:skill/zeta": (
                    f"requires {_REVIEWER}; unsupported projection: specialist on "
                    "codex (managed user delivery has no specialist target for codex)"
                ),
                _REVIEWER: (
                    "unsupported projection: specialist on codex "
                    "(managed user delivery has no specialist target for codex)"
                ),
            }
        }
    )


def test_update_reports_no_omissions_for_packages_on_other_hosts(
    artifacts: Path, consumer: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Codex only has the unrelated bundle, so it omits nothing."""
    _sk(capsys, "install", artifacts, "--bundle", _ALPHA, "-a", "cursor")
    _sk(capsys, "install", artifacts, "--bundle", _OTHER, "-a", "codex")

    report = _sk(capsys, "update", artifacts)

    assert_that(report["omitted"]).is_empty()
    assert_that((consumer / ".codex/skills/other/SKILL.md").is_file()).is_true()
    assert_that((consumer / _AGENT).is_file()).is_true()


@pytest.mark.parametrize(
    ("host", "agent"),
    [
        pytest.param("cursor", True, id="cursor-projects"),
        pytest.param("codex", False, id="codex-omits"),
    ],
)
def test_agent_source_basename_differs_from_its_id(
    tmp_path: Path,
    consumer: Path,
    capsys: pytest.CaptureFixture[str],
    host: str,
    agent: bool,
) -> None:
    """``id: reviewer`` at ``agents/security-review.md`` installs on any host."""
    artifacts = _publication(
        source=tmp_path / "src",
        destination=tmp_path / "out",
        filename="security-review.md",
    )

    report = _sk(capsys, "install", artifacts, "--bundle", _ZETA, "-a", host)

    assert_that((consumer / _AGENT).is_file()).is_equal_to(agent)
    if agent:
        assert_that(report["omitted"]).is_empty()
        assert_that((consumer / _AGENT).read_text()).is_equal_to(
            "---\nname: reviewer\ndescription: Reviews.\n---\n# reviewer\n"
        )
    else:
        assert_that(report["omitted"][host]).contains_key(_REVIEWER)
    assert_that((consumer / f".{host}/skills/zeta/SKILL.md").exists()).is_equal_to(
        agent
    )


@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"execSurface": {"frontmatter": ["hooks"]}}, id="execSurface"),
        pytest.param({"executionSurface": {"command": "x"}}, id="executionSurface"),
    ],
)
def test_specialist_with_any_execution_surface_is_refused(
    record: dict[str, Any],
) -> None:
    """Both index keys for an execution surface refuse a cursor-agent."""
    text = "---\nname: r\ndescription: Reviews.\n---\n# r\n"

    projected = project_specialist(
        text=text,
        name="r",
        record={"dialect": "claude-code-agent", "executionSurface": {}, **record},
    )

    assert_that(projected).is_equal_to(
        "unsupported projection: cursor-agent cannot carry the "
        "specialist's execution surface"
    )


def test_specialist_with_empty_execution_surface_projects() -> None:
    """The always-present empty ``executionSurface`` refuses nothing."""
    projected = project_specialist(
        text="---\nname: r\ndescription: Reviews.\n---\n# r\n",
        name="r",
        record={"dialect": "claude-code-agent", "executionSurface": {}},
    )

    assert_that(projected).is_instance_of(bytes)


def _package(directory: Path, members: dict[str, str | None]) -> VerifiedPackage:
    """Write a one-specialist artifact with hand-made members.

    Args:
        directory: Catalog directory.
        members: Member name to file text, or None for a symlink.

    Returns:
        A package whose digest matches the written tar.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, text in members.items():
            info = tarfile.TarInfo(name)
            if text is None:
                info.type = tarfile.SYMTYPE
                info.linkname = "elsewhere.md"
                archive.addfile(info)
                continue
            data = text.encode()
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    data = buffer.getvalue()
    (directory / "pub--zeta.tar").write_bytes(data)
    record = {
        "id": _REVIEWER,
        "role": "specialist",
        "path": "packages/pub/zeta/specialist/reviewer",
    }
    return VerifiedPackage(
        id=_ZETA,
        digest="sha256:" + hashlib.sha256(data).hexdigest(),
        source=cast(Any, None),
        index={"packages": [{"capabilities": [record]}]},
        attestation="absent",
    )


_ROOT = "packages/pub/zeta/specialist/reviewer/"
_TEXT = "---\nname: reviewer\ndescription: Reviews.\n---\n# r\n"


def test_role_documents_reads_the_one_markdown_entry_by_its_own_name(
    tmp_path: Path,
) -> None:
    """A nested or non-Markdown entry never counts beside the document."""
    package = _package(
        tmp_path,
        {
            _ROOT + "security-review.md": _TEXT,
            _ROOT + "notes.txt": "notes",
            _ROOT + "nested/other.md": _TEXT,
        },
    )

    found = list(
        role_documents(tmp_path, package, frozenset({_REVIEWER}), role="specialist")
    )

    assert_that([(key, text) for key, _, text in found]).is_equal_to(
        [(_REVIEWER, _TEXT)]
    )


@pytest.mark.parametrize(
    "members",
    [
        pytest.param({_ROOT + "notes.txt": "notes"}, id="none"),
        pytest.param({_ROOT + "a.md": _TEXT, _ROOT + "b.md": _TEXT}, id="two"),
        pytest.param({_ROOT + "a.md": None}, id="symlink"),
    ],
)
def test_role_documents_rejects_missing_or_ambiguous_documents(
    tmp_path: Path, members: dict[str, str | None]
) -> None:
    """Zero, several or non-regular Markdown entries stop the install."""
    package = _package(tmp_path, members)

    assert_that(list).raises(InstallError).when_called_with(
        role_documents(tmp_path, package, frozenset({_REVIEWER}), role="specialist")
    ).is_equal_to(f"missing or ambiguous document for {_REVIEWER}")


def test_role_documents_keeps_the_frontmatter_trust_check(tmp_path: Path) -> None:
    """A renamed document still fails when its surface differs from the record."""
    package = _package(
        tmp_path,
        {
            _ROOT
            + "security-review.md": (
                "---\nname: reviewer\ndescription: Reviews.\n"
                "hooks:\n  Stop: []\n---\n# r\n"
            )
        },
    )

    assert_that(list).raises(InstallError).when_called_with(
        role_documents(tmp_path, package, frozenset({_REVIEWER}), role="specialist")
    ).contains("policy-blocked", _REVIEWER)
