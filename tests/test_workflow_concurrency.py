"""Guard workflow concurrency against dropped scans and redundant PR runs (#659)."""

from pathlib import Path

import pytest
import yaml
from assertpy import assert_that

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github/workflows"
RUN_SCOPED = {
    "ci.yml",
    "codeql.yml",
    "install-plane-spike.yml",
    "link-check.yml",
    "scorecards.yml",
    "validate-lintro-version.yml",
}


@pytest.mark.parametrize(
    "path",
    sorted(WORKFLOWS.glob("*.yml")),
    ids=lambda path: path.name,
)
def test_workflow_concurrency(path: Path) -> None:
    """Keep independent runs separate and cancel superseded PR runs (#659)."""
    workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
    # PyYAML reads an unquoted on key as True. Actions also accepts scalar events.
    triggers = workflow.get("on", workflow.get(True))
    events = {triggers} if isinstance(triggers, str) else set(triggers)
    concurrency = workflow.get("concurrency", {})
    group = concurrency.get("group") if isinstance(concurrency, dict) else concurrency

    # The reusable AI review workflow owns its concurrency group.
    if "pull_request" in events and path.name != "ai-review.yml":
        assert_that(group).is_not_none().is_not_empty()

    # deploy-pages.yml serializes eligible main runs in the constant 'pages'
    # group (cancel-in-progress: false) and only compares github.ref ==
    # 'refs/heads/main' so off-main dispatches get an isolated run_id group.
    if path.name == "deploy-pages.yml":
        assert_that(concurrency["cancel-in-progress"]).is_false()
        assert_that(group).is_instance_of(str)
        assert_that(str(group)).contains("github.ref == 'refs/heads/main'")
        assert_that(str(group)).contains("github.run_id")
    elif (
        group
        and events.intersection({"push", "schedule", "workflow_dispatch"})
        and events - {"workflow_dispatch"} != {"release"}
    ):
        assert_that(group).does_not_contain("github.ref")

    if path.name in RUN_SCOPED:
        assert_that(group).contains(
            "${{ github.workflow_ref }}-${{ github.event_name }}",
            "github.event_name == 'pull_request' && "
            "github.event.pull_request.number || github.run_id",
            "github.event_name == 'pull_request' && 'pr' || github.run_attempt",
        )
        assert_that(concurrency["cancel-in-progress"]).is_equal_to(
            "${{ github.event_name == 'pull_request' }}",
        )
