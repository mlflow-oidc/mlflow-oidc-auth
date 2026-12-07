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
    loosen it. Pinning the rules here means a loosened check also has to change this test, which
    shows in review. A read-only token is all it may hold (AGENTS.md, agentic CI).
    """
    if not WORKFLOWS.is_dir():
        pytest.skip("run from a source checkout: .github/workflows is not shipped in the package")
    data = yaml.safe_load((WORKFLOWS / "pr-validate-title.yml").read_text())
    # PyYAML reads the bare key `on` as True
    assert set(data[True]) == {"pull_request"}
    assert data["permissions"] == {"pull-requests": "read"}
    uses_prefix = "amannn/action-semantic-pull-request"
    assert _step_input("pr-validate-title.yml", uses_prefix, "subjectPattern") == "^(?![A-Z]).+$"
    assert _step_input("pr-validate-title.yml", uses_prefix, "headerPattern") == r"^(\w*)(?:\(([\w$.\-*/ ]*)\))?: (.*)$"
    with pytest.raises(KeyError):
        # wip posts a commit status, which a read-only token cannot do
        _step_input("pr-validate-title.yml", uses_prefix, "wip")


def test_pr_title_and_commit_message_checks_allow_the_same_types():
    title_types = set(_step_input("pr-validate-title.yml", "amannn/action-semantic-pull-request", "types").split())
    commit_types = {t.strip() for t in _step_input("commit-message-check.yml", "webiny/action-conventional-commits", "allowed-commit-types").split(",")}
    assert title_types == commit_types
