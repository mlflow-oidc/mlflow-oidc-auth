"""The PR-title and commit-message checks must accept the same Conventional Commit types.

Squash merges use the PR title as the commit subject, so a type one check allows and the other
rejects blocks a merge (as `refactor` did before #477). Only the type lists are compared; the
title check's subject and header patterns have no counterpart in the commit check.
"""

from pathlib import Path

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"


def _step_input(workflow: str, uses_prefix: str, key: str) -> str:
    if not WORKFLOWS.is_dir():
        pytest.skip("run from a source checkout: .github/workflows is not shipped in the package")
    data = yaml.safe_load((WORKFLOWS / workflow).read_text())
    for job in data["jobs"].values():
        for step in job.get("steps", []):
            if step.get("uses", "").startswith(uses_prefix):
                return step["with"][key]
    raise AssertionError(f"{workflow}: no step using {uses_prefix}")


def test_pr_title_check_keeps_its_rules():
    """
    The title check runs on pull_request, so a PR supplies its own copy of the workflow and could
    loosen it. The whole job is pinned here: trigger, token, job keys, the action's commit and
    every input. Loosening the check in any way also has to change this test, which shows in
    review. A read-only token is all it may hold (AGENTS.md, agentic CI).
    """
    if not WORKFLOWS.is_dir():
        pytest.skip("run from a source checkout: .github/workflows is not shipped in the package")
    data = yaml.safe_load((WORKFLOWS / "pr-validate-title.yml").read_text())
    # PyYAML reads the bare key `on` as True
    assert data[True] == {"pull_request": {"types": ["opened", "edited", "reopened", "synchronize"]}}
    assert data["permissions"] == {"pull-requests": "read"}
    assert set(data) == {"name", True, "permissions", "jobs"}
    assert list(data["jobs"]) == ["main"]
    job = data["jobs"]["main"]
    # No job-level permissions, if, continue-on-error or other override
    assert set(job) == {"name", "runs-on", "steps"}
    check, hint = job["steps"]
    assert check == {
        "uses": "amannn/action-semantic-pull-request@2252a14e810aa9b85c2d560bd7070c802206ecf6",
        "env": {"GITHUB_TOKEN": "${{ secrets.GITHUB_TOKEN }}"},
        "with": {
            # wip is absent: it posts a commit status, which needs a write token
            "types": check["with"]["types"],  # compared with the commit check below
            "requireScope": False,
            "subjectPattern": "^(?![A-Z]).+$",
            "subjectPatternError": check["with"]["subjectPatternError"],  # message text only
            "headerPattern": r"^(\w*)(?:\(([\w$.\-*/ ]*)\))?: (.*)$",
            "headerPatternCorrespondence": "type, scope, subject",
        },
    }
    # The hint step only prints fixed text on failure
    assert hint["if"] == "failure()"
    assert "${{" not in hint["run"]


def test_pr_title_and_commit_message_checks_allow_the_same_types():
    title_types = set(_step_input("pr-validate-title.yml", "amannn/action-semantic-pull-request", "types").split())
    commit_types = {t.strip() for t in _step_input("commit-message-check.yml", "webiny/action-conventional-commits", "allowed-commit-types").split(",")}
    assert title_types == commit_types
