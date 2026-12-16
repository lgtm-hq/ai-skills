"""Exercise how a Pages deployment chooses the revision it publishes."""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404 - runs git and the repository's own script with explicit argv
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from assertpy import assert_that

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "ci" / "site" / "resolve-deploy-revision.sh"
WORKFLOW = REPO / ".github" / "workflows" / "deploy-pages.yml"
BASH = shutil.which("bash") or "/bin/bash"
GIT = shutil.which("git") or "/usr/bin/git"
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def git(repo: Path, *args: str) -> str:
    """Run git in a scratch repository and return its trimmed output.

    Args:
        repo: Repository directory.
        *args: Git arguments.

    Returns:
        Standard output without surrounding whitespace.
    """
    result = subprocess.run(  # nosec B603 - fixed git binary and arguments
        [GIT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, **GIT_ENV},
    )
    return result.stdout.strip()


def add_commit(repo: Path, path: str) -> str:
    """Change one file, record it as a new revision and return the revision SHA.

    Args:
        repo: Repository directory.
        path: File to change, relative to the repository.

    Returns:
        The new revision SHA.
    """
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("a", encoding="utf-8") as handle:
        handle.write("change\n")
    git(repo, "add", "--", path)
    git(repo, "commit", "--quiet", "--no-gpg-sign", "-m", f"change {path}")
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Create an empty scratch repository on main.

    Args:
        tmp_path: Pytest temporary directory.

    Returns:
        The repository directory.
    """
    directory = tmp_path / "repo"
    directory.mkdir()
    git(directory, "init", "--quiet", "--initial-branch=main")
    return directory


def fake_curl(directory: Path, status: str, body: str) -> Path:
    """Install a curl stand-in that serves one canned response.

    It writes `body` to the file named after `--output` and prints `status`,
    like `curl --output FILE --write-out '%{http_code}'`.

    Args:
        directory: Where to create the bin directory.
        status: HTTP status to print.
        body: Response body to write.

    Returns:
        The bin directory to put first on PATH.
    """
    bin_dir = directory / "fake-bin"
    bin_dir.mkdir(exist_ok=True)
    (directory / "fake-body").write_text(body, encoding="utf-8")
    script = bin_dir / "curl"
    script.write_text(
        "#!/bin/sh\n"
        'out=""\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "--output" ]; then out="$2"; shift; fi\n'
        "  shift\n"
        "done\n"
        f'cat "{directory / "fake-body"}" > "$out"\n'
        f"printf '%s' '{status}'\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    return bin_dir


def resolve(
    repo: Path,
    *,
    main: str,
    checked: list[str],
    checkout: bool = False,
    deployed: str | None = "",
    live: tuple[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
    """Run the resolver with a given tip of main and set of checked revisions.

    Args:
        repo: Repository containing the revisions.
        main: Value for MAIN_SHA, the tip of main.
        checked: Revisions whose quality run succeeded.
        checkout: Whether the resolver checks out its choice.
        deployed: Value for DEPLOYED_SHA; None reads the live catalog instead.
        live: HTTP status and body a fake curl returns for the live catalog.

    Returns:
        The completed process and the key/value pairs written to GITHUB_OUTPUT.
    """
    output = repo.parent / "output"
    output.write_text("", encoding="utf-8")
    env = {
        **GIT_ENV,
        "PATH": os.pathsep.join([str(Path(GIT).parent), "/usr/bin", "/bin"]),
        "MAIN_SHA": main,
        "CHECKED_SHAS": "\n".join(checked),
        "CHECKOUT": "true" if checkout else "false",
        "GITHUB_OUTPUT": str(output),
    }
    if deployed is not None:
        env["DEPLOYED_SHA"] = deployed
    if live is not None:
        env["PATH"] = os.pathsep.join([str(fake_curl(repo.parent, *live)), env["PATH"]])
        env["SITE_CATALOG_URL"] = "https://pages.invalid/ai-skills/catalog.json"
    result = subprocess.run(  # nosec B603 - fixed script path and arguments
        [BASH, str(SCRIPT)],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    pairs = dict(
        line.split("=", 1)
        for line in output.read_text(encoding="utf-8").splitlines()
        if line
    )
    return result, pairs


def test_deploys_the_checked_tip_of_main(repo: Path) -> None:
    """The newest commit deploys once its quality run succeeds.

    Args:
        repo: Scratch repository.
    """
    tip = add_commit(repo, "docs/guide.md")
    result, output = resolve(repo, main=tip, checked=[tip])
    assert_that(result.returncode).is_equal_to(0)
    assert_that(output).is_equal_to({"deploy": "true", "sha": tip})


def test_displaced_queue_still_publishes_the_newest_checked_commit(repo: Path) -> None:
    """Overlap: older A finishes late and replaces newer B's pending run.

    Both A's and B's quality runs succeeded. Whichever deployment run survives
    the single-pending concurrency queue publishes B, never A.

    Args:
        repo: Scratch repository.
    """
    older = add_commit(repo, "docs/a.md")
    newer = add_commit(repo, "docs/b.md")
    _, output = resolve(repo, main=newer, checked=[older, newer])
    assert_that(output).is_equal_to({"deploy": "true", "sha": newer})
    _, reordered = resolve(repo, main=newer, checked=[newer, older])
    assert_that(reordered).is_equal_to({"deploy": "true", "sha": newer})


def test_unrelated_later_push_keeps_the_checked_site(repo: Path) -> None:
    """A later push that started no quality run does not block the checked docs.

    Args:
        repo: Scratch repository.
    """
    docs = add_commit(repo, "docs/guide.md")
    unrelated = add_commit(repo, "src/engine.py")
    result, output = resolve(repo, main=unrelated, checked=[docs])
    assert_that(output).is_equal_to({"deploy": "true", "sha": docs})
    assert_that(result.stdout).contains("newest checked commit")


def test_pending_or_failed_newer_check_keeps_the_last_good_site(repo: Path) -> None:
    """A newer site change without a successful check is not published yet.

    Args:
        repo: Scratch repository.
    """
    good = add_commit(repo, "docs/a.md")
    pending = add_commit(repo, "docs/b.md")
    _, output = resolve(repo, main=pending, checked=[good])
    assert_that(output).is_equal_to({"deploy": "true", "sha": good})


def test_ignores_checked_revisions_that_are_not_on_main(repo: Path) -> None:
    """A checked revision outside main's first-parent history is never chosen.

    Args:
        repo: Scratch repository.
    """
    base = add_commit(repo, "docs/a.md")
    git(repo, "checkout", "--quiet", "-b", "side")
    side = add_commit(repo, "docs/side.md")
    git(repo, "checkout", "--quiet", "main")
    tip = add_commit(repo, "src/engine.py")
    _, output = resolve(repo, main=tip, checked=[side])
    assert_that(output).is_equal_to({"deploy": "false"})
    _, with_base = resolve(repo, main=tip, checked=[side, base])
    assert_that(with_base).is_equal_to({"deploy": "true", "sha": base})


def test_checks_out_the_chosen_revision(repo: Path) -> None:
    """The build runs on the chosen revision, so its stamp names that commit.

    Args:
        repo: Scratch repository.
    """
    chosen = add_commit(repo, "docs/a.md")
    tip = add_commit(repo, "src/engine.py")
    result, _ = resolve(repo, main=tip, checked=[chosen], checkout=True)
    assert_that(result.returncode).is_equal_to(0)
    assert_that(git(repo, "rev-parse", "HEAD")).is_equal_to(chosen)


def test_rejects_an_unreadable_tip(repo: Path) -> None:
    """An unreadable tip of main fails closed.

    Args:
        repo: Scratch repository.
    """
    add_commit(repo, "docs/a.md")
    result, output = resolve(repo, main="not-a-sha", checked=[])
    assert_that(result.returncode).is_equal_to(1)
    assert_that(output).is_empty()


def test_rerun_of_the_deployed_commit_never_rolls_back(repo: Path) -> None:
    """A deployed, then B deployed, then B's quality run is rerun.

    While the rerun runs (or after it fails) only A counts as checked. The
    resolver must not publish A behind the live B.

    Args:
        repo: Scratch repository.
    """
    older = add_commit(repo, "docs/a.md")
    _, first = resolve(repo, main=older, checked=[older], deployed="")
    assert_that(first).is_equal_to({"deploy": "true", "sha": older})
    newer = add_commit(repo, "docs/b.md")
    _, second = resolve(repo, main=newer, checked=[older, newer], deployed=older)
    assert_that(second).is_equal_to({"deploy": "true", "sha": newer})
    result, rerun = resolve(repo, main=newer, checked=[older], deployed=newer)
    assert_that(rerun).is_equal_to({"deploy": "false"})
    assert_that(result.stdout).contains("older than the deployed")
    _, again = resolve(repo, main=newer, checked=[older, newer], deployed=newer)
    assert_that(again).is_equal_to({"deploy": "true", "sha": newer})


def test_unknown_deployed_commit_fails_closed(repo: Path) -> None:
    """A live commit missing from history stops the deployment.

    Args:
        repo: Scratch repository.
    """
    tip = add_commit(repo, "docs/a.md")
    result, output = resolve(repo, main=tip, checked=[tip], deployed="d" * 40)
    assert_that(result.returncode).is_equal_to(1)
    assert_that(output).is_empty()


def test_reads_the_deployed_commit_from_the_live_catalog(repo: Path) -> None:
    """The floor comes from the live catalog.json, which the build stamps.

    Args:
        repo: Scratch repository.
    """
    older = add_commit(repo, "docs/a.md")
    newer = add_commit(repo, "docs/b.md")
    catalog = (
        '{\n  "schema_version": 1,\n'
        f'  "commit_sha": "{newer}",\n'
        '  "channel": "x"\n}\n'
    )
    _, floored = resolve(
        repo, main=newer, checked=[older], deployed=None, live=("200", catalog)
    )
    assert_that(floored).is_equal_to({"deploy": "false"})
    _, first = resolve(
        repo, main=newer, checked=[older], deployed=None, live=("404", "Not Found")
    )
    assert_that(first).is_equal_to({"deploy": "true", "sha": older})
    result, broken = resolve(
        repo, main=newer, checked=[older], deployed=None, live=("500", "")
    )
    assert_that(result.returncode).is_equal_to(1)
    assert_that(broken).is_empty()


def workflow() -> dict[str, Any]:
    """Load deploy-pages.yml.

    Returns:
        The parsed workflow.
    """
    return cast("dict[str, Any]", yaml.safe_load(WORKFLOW.read_text(encoding="utf-8")))


def evaluate(expression: str, context: dict[str, Any]) -> Any:
    """Evaluate the subset of GitHub expression syntax the workflow uses.

    Supports context paths, string literals, ==, &&, ||, parentheses and
    format(). Like GitHub, `a && b || c` yields a value, not a boolean.

    Args:
        expression: Expression text without the surrounding braces.
        context: Values for context paths such as github.event_name.

    Returns:
        The expression's value.
    """
    tokens: list[str] = re.findall(
        r"'[^']*'|[\w.-]+(?=\()|[\w.-]+|==|&&|\|\||[(),]",
        expression,
    )
    position = 0

    def peek() -> str | None:
        return tokens[position] if position < len(tokens) else None

    def take() -> str:
        nonlocal position
        position += 1
        return tokens[position - 1]

    def primary() -> Any:
        token = take()
        if token == "(":  # nosec B105 - an expression token, not a secret
            inner = either()
            take()
            return inner
        if token.startswith("'"):
            return token[1:-1]
        if peek() == "(":
            take()
            args = [either()]
            while peek() == ",":
                take()
                args.append(either())
            take()
            template, *rest = args
            return re.sub(r"\{(\d+)\}", lambda m: str(rest[int(m.group(1))]), template)
        value: Any = context
        for part in token.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def equality() -> Any:
        left = primary()
        while peek() == "==":
            take()
            left = left == primary()
        return left

    def both() -> Any:
        left = equality()
        while peek() == "&&":
            take()
            right = equality()
            left = right if left else left
        return left

    def either() -> Any:
        left = both()
        while peek() == "||":
            take()
            right = both()
            left = left or right
        return left

    return either()


def run_context(
    conclusion: str, *, run_id: int, head_branch: str = "main"
) -> dict[str, Any]:
    """Context of a deploy run triggered by a completed quality run.

    Args:
        conclusion: The quality run's conclusion.
        run_id: This deploy run's id.
        head_branch: The quality run's branch.

    Returns:
        A github context for evaluate().
    """
    return {
        "github": {
            "event_name": "workflow_run",
            "ref": "refs/heads/main",
            "repository": "lgtm-hq/ai-skills",
            "run_id": run_id,
            "event": {
                "workflow_run": {
                    "conclusion": conclusion,
                    "event": "push",
                    "head_branch": head_branch,
                    "head_repository": {"full_name": "lgtm-hq/ai-skills"},
                },
            },
        },
    }


def concurrency_group(context: dict[str, Any]) -> str:
    """Evaluate the workflow's concurrency group for a run.

    Args:
        context: The run's github context.

    Returns:
        The concurrency group name.
    """
    group = workflow()["concurrency"]["group"].strip()
    return str(evaluate(group.removeprefix("${{").removesuffix("}}"), context))


def test_ineligible_runs_cannot_displace_a_pending_deploy() -> None:
    """While one deploy runs, newer B queues; older A then fails or is cancelled.

    B's run joins the shared pages group. A's run gets a group of its own, so
    it cannot replace B's pending run before skipping its build.
    """
    running = concurrency_group(run_context("success", run_id=1))
    pending = concurrency_group(run_context("success", run_id=2))
    assert_that(running).is_equal_to("pages")
    assert_that(pending).is_equal_to("pages")
    for conclusion in ("failure", "cancelled", "skipped"):
        late = concurrency_group(run_context(conclusion, run_id=3))
        assert_that(late).is_equal_to("pages-ineligible-3")
    off_main = concurrency_group(
        run_context("success", run_id=4, head_branch="feature")
    )
    assert_that(off_main).is_equal_to("pages-ineligible-4")
    dispatch = {
        "github": {
            "event_name": "workflow_dispatch",
            "ref": "refs/heads/main",
            "run_id": 5,
        }
    }
    assert_that(concurrency_group(dispatch)).is_equal_to("pages")


def test_concurrency_eligibility_matches_the_build_condition() -> None:
    """The group's eligibility test is exactly the build job's if: condition."""
    loaded = workflow()

    def squash(text: str) -> str:
        return " ".join(text.split())

    condition = squash(loaded["jobs"]["build"]["if"])
    group = squash(loaded["concurrency"]["group"])
    fallback = "format('pages-ineligible-{0}', github.run_id)"
    assert_that(group).is_equal_to(
        f"${{{{ ({condition}) && 'pages' || {fallback} }}}}",
    )
    assert_that(loaded["concurrency"]["cancel-in-progress"]).is_false()


def test_workflow_resolves_inside_the_serialized_pages_group() -> None:
    """The resolver runs in the build job and reads the live catalog."""
    loaded = workflow()
    build = loaded["jobs"]["build"]
    assert_that(build["permissions"]).contains_entry({"actions": "read"})
    steps = {step.get("id"): step for step in build["steps"]}
    assert_that(steps["revision"]["run"]).contains("resolve-deploy-revision.sh")
    assert_that(build["outputs"]["deploy"]).contains("steps.revision.outputs.deploy")
    harden = build["steps"][0]["with"]["allowed-endpoints"].split()
    assert_that(harden).contains("lgtm-hq.github.io:443")
    assert_that(loaded["jobs"]["deploy"]["if"]).contains("needs.build.outputs.deploy")
