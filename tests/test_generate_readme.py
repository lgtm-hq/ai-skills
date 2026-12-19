"""Tests for ``scripts/generate_readme.py``."""

from __future__ import annotations

import json
import tomllib
import warnings
from pathlib import Path

import pytest
from assertpy import assert_that

import ai_skills_engine.generate.readme as mod


def _write_skill(*, repo_root: Path, skill_id: str, description: str) -> None:
    """Create a minimal skill directory for tests.

    Args:
        repo_root: Fake repository root.
        skill_id: Skill directory name under ``skills/``.
        description: Frontmatter description value.
    """
    skill_dir = repo_root / "skills" / skill_id
    skill_dir.mkdir(parents=True, exist_ok=True)
    skill_dir.joinpath("SKILL.md").write_text(
        f"---\nname: {skill_id}\ndescription: {description}\n---\n",
        encoding="utf-8",
    )


def _write_fake_repo(*, repo_root: Path) -> None:
    """Populate a fake repository with skills, bundles, pyproject, README.

    Args:
        repo_root: Fake repository root.
    """
    _write_skill(
        repo_root=repo_root,
        skill_id="alpha",
        description="Do alpha things. Use when asked for alpha.",
    )
    _write_skill(
        repo_root=repo_root,
        skill_id="beta",
        description="Do beta things.",
    )
    repo_root.joinpath("bundles.yaml").write_text(
        """
groups:
  core:
    id: core
    name: Core Workflow
    description: Everyday workflow skills.
    skills:
      - alpha
ungrouped:
  - beta
""",
        encoding="utf-8",
    )
    repo_root.joinpath("pyproject.toml").write_text(
        '[project]\nname = "fake"\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    repo_root.joinpath("README.md").write_text(
        "# fake\n\n"
        "The npm version matches the git release tag "
        "(`@0.0.1` ↔ `v0.0.1`):\n\n"
        "```bash\nbunx --package=@lgtm-hq/ai-skills@0.0.1 skill\n"
        "bunx skills add lgtm-hq/ai-skills@v0.0.1 -g\n"
        "gh release download v0.0.1 -R lgtm-hq/ai-skills\n```\n\n"
        "## Plugins\n\n"
        "<!-- plugins:start -->\nstale\n<!-- plugins:end -->\n\n"
        "## License\n",
        encoding="utf-8",
    )


def test_render_readme_builds_plugin_table(tmp_path: Path) -> None:
    """Groups render as a plugin table with ids and skill links."""

    _write_fake_repo(repo_root=tmp_path)

    rendered = mod.render_readme(repo_root=tmp_path)

    assert_that(rendered).contains("| Plugin | Id | Description | Skills |")
    assert_that(rendered).contains("| Core Workflow | `core` |")
    assert_that(rendered).contains("Everyday workflow skills.")
    assert_that(rendered).contains("[alpha](skills/alpha/SKILL.md)")
    assert_that(rendered).does_not_contain("Use when asked for alpha.")
    assert_that(rendered).does_not_contain("stale")


def test_render_readme_omits_ungrouped_from_plugin_table(tmp_path: Path) -> None:
    """Ungrouped skills are noted, not listed as marketplace plugins."""

    _write_fake_repo(repo_root=tmp_path)

    rendered = mod.render_readme(repo_root=tmp_path)

    assert_that(rendered).contains(
        "Skills listed under `ungrouped` in `bundles.yaml` "
        "are not marketplace plugins.",
    )
    assert_that(rendered).contains(
        "See [AGENTS.md](./AGENTS.md) for the full skill index.",
    )
    assert_that(rendered).does_not_contain("### Other")
    assert_that(rendered).does_not_contain("| `beta` |")
    assert_that(rendered).does_not_contain("[beta](skills/beta/SKILL.md)")


def test_render_readme_omits_ungrouped_note_when_empty(tmp_path: Path) -> None:
    """An empty ungrouped list does not emit the marketplace-plugin note."""

    _write_fake_repo(repo_root=tmp_path)
    tmp_path.joinpath("bundles.yaml").write_text(
        """
groups:
  core:
    id: core
    name: Core Workflow
    description: Everyday workflow skills.
    skills:
      - alpha
      - beta
ungrouped: []
""",
        encoding="utf-8",
    )

    rendered = mod.render_readme(repo_root=tmp_path)

    assert_that(rendered).does_not_contain(
        "Skills listed under `ungrouped` in `bundles.yaml` "
        "are not marketplace plugins.",
    )
    assert_that(rendered).contains("[beta](skills/beta/SKILL.md)")


def test_repo_readme_install_paths_and_budget() -> None:
    """Keep the launcher quickstart short and verify the installed receipt."""
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text(
        encoding="utf-8",
    )
    lines = readme.splitlines()
    start = lines.index("```bash")
    commands = lines[start + 1 : lines.index("```", start + 1)]
    assert_that(len(lines)).is_less_than_or_equal_to(200)
    if len(lines) > 150:
        warnings.warn("README exceeds the 150-line target", stacklevel=2)
    assert_that(start + 1).is_less_than_or_equal_to(40)
    assert_that(len(commands)).is_less_than_or_equal_to(3)
    assert_that(commands[1:]).is_equal_to(
        [
            "sk install -y --scope user -a cursor --bundle review",
            "sk doctor -a cursor",
        ],
    )
    assert_that(readme).contains(
        "docs/legacy-v1.md",
        "docs/quickstart.md",
        "attestation=verified",
        "`--skill <id>` is an alias for `--bundle <id>`",
        "claude plugin marketplace add lgtm-hq/ai-skills@v",
        "copilot plugin marketplace add lgtm-hq/ai-skills",
        "https://lgtm-hq.github.io/ai-skills/llms.txt",
    )
    assert_that(readme).does_not_match(r"--all\b")


def test_readme_launcher_pin_matches_prose_and_project_version() -> None:
    """Keep the install command, release guidance and marketplace tag in sync."""
    root = Path(__file__).resolve().parents[1]
    with (root / "pyproject.toml").open("rb") as project:
        version = tomllib.load(project)["project"]["version"]
    readme = (root / "README.md").read_text(encoding="utf-8")
    install = readme.split("## Install\n", 1)[1].split("\n## ", 1)[0]
    intro, commands = install.split("```bash\n", 1)
    assert_that(intro).contains(f"`@{version}` ↔ `v{version}`")
    assert_that(commands.splitlines()[0]).is_equal_to(
        f"bun add --global --ignore-scripts @lgtm-hq/ai-skills@{version}",
    )
    assert_that(readme).contains(
        f"claude plugin marketplace add lgtm-hq/ai-skills@v{version}`",
    )
    assert_that(install).does_not_contain("git clone", "--projector")
    assert_that(readme.lower()).does_not_contain("unreleased")


def test_parity_drift_and_missing_evidence(tmp_path: Path) -> None:
    """Reject hand edits and distinguish policy results from unassessed hosts."""
    _write_fake_repo(repo_root=tmp_path)
    root = tmp_path / "docs/parity/evidence/cursor/ide"
    for policy, state in (("none", "partial"), ("restricted", "policy-blocked")):
        path = root / policy / "skill-user-user-explode.yaml"
        path.parent.mkdir(parents=True)
        path.write_text(
            f"interface: ide\nversion: '1.0'\npolicy: {policy}\nstate: {state}\n",
            encoding="utf-8",
        )
    readme = tmp_path / "README.md"
    with pytest.raises(ValueError, match="parity:start"):
        mod.render_readme(repo_root=tmp_path)
    with readme.open("a", encoding="utf-8") as stream:
        stream.write("\n<!-- parity:start -->\n<!-- parity:end -->\n")
    args = ["--repo-root", str(tmp_path)]
    assert_that(mod.main(args)).is_zero()
    rendered = readme.read_text(encoding="utf-8")
    assert_that(rendered).contains(
        "IDE 1.0 partial",
        "| `-a copilot` | `~/.copilot/skills` | unverified |",
        "| Core Workflow |",
    )
    assert_that(rendered).does_not_contain("policy-blocked")
    assert_that(mod.main([*args, "--check"])).is_zero()
    readme.write_text(rendered.replace("partial", "supported"), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        mod.main([*args, "--check"])
    assert_that(exc.value.code).is_equal_to(1)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("", "must be a mapping"),
        ("- ide\n", "must be a mapping"),
        ("interface: ide\nversion: '1.0'\n", "string 'state'"),
        ("interface: 1\nversion: '1.0'\nstate: partial\n", "string 'interface'"),
        ("interface: ide\nversion: true\nstate: partial\n", "string 'version'"),
        (
            "interface: ide\nversion: '1.0'\nstate: partial\npolicy: [x]\n",
            "'policy' must be a string",
        ),
    ],
)
def test_parity_rejects_malformed_evidence(
    tmp_path: Path,
    content: str,
    message: str,
) -> None:
    """Name the evidence file when a record is empty, not a mapping or incomplete."""
    _write_fake_repo(repo_root=tmp_path)
    path = (
        tmp_path / "docs/parity/evidence/cursor/ide/none/skill-user-user-explode.yaml"
    )
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    with tmp_path.joinpath("README.md").open("a", encoding="utf-8") as stream:
        stream.write("\n<!-- parity:start -->\n<!-- parity:end -->\n")
    with pytest.raises(mod.ParityEvidenceError, match=message) as exc:
        mod.render_readme(repo_root=tmp_path)
    assert_that(str(exc.value)).contains(
        "docs/parity/evidence/cursor/ide/none/skill-user-user-explode.yaml",
    )


def test_parity_rejects_numeric_version(tmp_path: Path) -> None:
    """Reject unquoted numeric versions to prevent YAML float/int coercion (e.g. 1.10 -> 1.1)."""
    _write_fake_repo(repo_root=tmp_path)
    path = (
        tmp_path / "docs/parity/evidence/cursor/ide/none/skill-user-user-explode.yaml"
    )
    path.parent.mkdir(parents=True)
    path.write_text("interface: ide\nversion: 1.10\nstate: partial\n", encoding="utf-8")
    with tmp_path.joinpath("README.md").open("a", encoding="utf-8") as stream:
        stream.write("\n<!-- parity:start -->\n<!-- parity:end -->\n")
    with pytest.raises(mod.ParityEvidenceError, match="must be a quoted string, not a number") as exc:
        mod.render_readme(repo_root=tmp_path)
    assert_that(str(exc.value)).contains(
        "docs/parity/evidence/cursor/ide/none/skill-user-user-explode.yaml",
    )


def test_repo_readme_plugin_suffix_matches_marketplace_name() -> None:
    """Host install suffixes match the generated Claude marketplace name."""

    repo_root = Path(__file__).resolve().parents[1]
    readme = (repo_root / "README.md").read_text(encoding="utf-8")
    marketplace_path = repo_root / ".claude-plugin" / "marketplace.json"
    marketplace = json.loads(
        marketplace_path.read_text(encoding="utf-8"),
    )
    name = str(marketplace["name"])

    assert_that(readme).contains(f"claude plugin install git-pr@{name}")
    assert_that(readme).contains(f"copilot plugin install git-pr@{name}")
    gateway = (repo_root / "docs/legacy-v1.md").read_text(encoding="utf-8")
    assert_that(gateway).contains(f"~/.cursor/plugins/local/{name}")


def test_render_readme_syncs_version_pins_to_pyproject(tmp_path: Path) -> None:
    """Release-tag pins are rewritten to the pyproject.toml version."""

    _write_fake_repo(repo_root=tmp_path)

    rendered = mod.render_readme(repo_root=tmp_path)

    assert_that(rendered).contains("@lgtm-hq/ai-skills@9.9.9")
    assert_that(rendered).contains("lgtm-hq/ai-skills@v9.9.9")
    assert_that(rendered).contains("gh release download v9.9.9")
    assert_that(rendered).contains("`@9.9.9` ↔ `v9.9.9`")
    assert_that(rendered).does_not_contain("v0.0.1")
    assert_that(rendered).does_not_contain("@lgtm-hq/ai-skills@0.0.1")
    assert_that(rendered).does_not_contain("`@0.0.1` ↔ `v0.0.1`")


def test_render_readme_requires_markers(tmp_path: Path) -> None:
    """A README without plugin markers is rejected."""

    _write_fake_repo(repo_root=tmp_path)
    tmp_path.joinpath("README.md").write_text("# fake\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must contain"):
        mod.render_readme(repo_root=tmp_path)


def test_render_readme_table_cells_are_single_line(tmp_path: Path) -> None:
    """Plugin table cells collapse YAML newlines and escape pipes."""

    _write_fake_repo(repo_root=tmp_path)
    tmp_path.joinpath("bundles.yaml").write_text(
        """
groups:
  core:
    id: core
    name: |
      Core | Workflow
    description: |
      Everyday | workflow
      skills.
    skills:
      - alpha
ungrouped:
  - beta
""",
        encoding="utf-8",
    )

    rendered = mod.render_readme(repo_root=tmp_path)

    assert_that(rendered).contains(
        "| Core \\| Workflow | `core` | Everyday \\| workflow skills. |",
    )
    assert_that(rendered).does_not_contain("Everyday | workflow\n")
    assert_that(rendered).does_not_contain("Core | Workflow\n")


def test_repo_readme_is_up_to_date() -> None:
    """Production README.md must match its generated content."""

    repo_root = Path(__file__).resolve().parents[1]

    rendered = mod.render_readme(repo_root=repo_root)
    existing = (repo_root / "README.md").read_text(encoding="utf-8")

    assert_that(existing).is_equal_to(rendered)
