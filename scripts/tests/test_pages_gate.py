"""Tests of the check that stands before a deployment of the docs site,
``scripts/pages_gate.py``."""

import io
import json
from typing import Any

import pytest

import pages_gate

# The shapes of GitHub's "get an environment" answer, cut to what is read.
REVIEWERS = {
    "type": "required_reviewers",
    "prevent_self_review": False,
    "reviewers": [{"type": "User", "reviewer": {"login": "someone"}}],
}
BRANCH_POLICY = {"type": "branch_policy"}


def check(answer: str, monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setattr("sys.stdin", io.StringIO(answer))
    return pages_gate.main()


def test_an_environment_with_a_required_reviewer_may_be_deployed_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environment = {"protection_rules": [BRANCH_POLICY, REVIEWERS]}

    assert check(json.dumps(environment), monkeypatch) == 0


@pytest.mark.parametrize(
    "answer",
    [
        # As GitHub creates an environment that a workflow names.
        {"name": "github-pages", "protection_rules": []},
        # As GitHub creates it when Pages is switched on.
        {"name": "github-pages", "protection_rules": [BRANCH_POLICY]},
        {"protection_rules": [{"type": "wait_timer", "wait_timer": 30}]},
        {"protection_rules": [{**REVIEWERS, "reviewers": []}]},
        # An error's body, such as for an environment that does not exist.
        {"message": "Not Found", "status": "404"},
    ],
)
def test_without_a_required_reviewer_nothing_is_deployed(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: dict[str, Any],
) -> None:
    assert check(json.dumps(answer), monkeypatch) == 1

    assert "no required reviewer" in capsys.readouterr().out


def test_no_answer_deploys_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    assert check("", monkeypatch) == 1
