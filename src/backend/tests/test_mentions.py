"""Whom an @ names, and what becomes of it outside the factory."""

import pytest

from openfactory.agents.base import AgentSend
from openfactory.mentions import mentioned, quoted
from openfactory.messages import Answer
from openfactory.models import AgentRole, utcnow


def _answer(text: str) -> Answer:
    return Answer.model_validate(
        {
            "type": "answer",
            "step": 3,
            "from": "human",
            "time": utcnow(),
            "question_step": 2,
            "choice": None,
            "text": text,
            "accepted_problems": [],
        }
    )


@pytest.mark.parametrize(
    ("text", "roles"),
    [
        ("@tester: cover it", {AgentRole.TESTER}),
        ("Ask (@Tester), then @implementer.", {AgentRole.TESTER, AgentRole.IMPLEMENTER}),
        ("line one\n@plan-reviewer and @implementation_reviewer", {
            AgentRole.PLAN_REVIEWER,
            AgentRole.IMPLEMENTATION_REVIEWER,
        }),
        ("me@tester.example, src/@tester, `@tester`, @tester-bot, @somebody, @testers", set()),
    ],
)
def test_an_at_names_an_agent(text: str, roles: set[AgentRole]) -> None:
    assert mentioned(_answer(text)) == roles


def test_nobody_on_github_is_notified_by_an_agents_name() -> None:
    assert quoted("@tester and @octocat: see `@tester`") == "`@tester` and @octocat: see `@tester`"


def test_only_a_delegates_words_have_to_be_passed_on(tmp_path) -> None:
    given = {"0003-clarify/out/answer.json": _answer("@tester @orchestrator go on")}
    request = AgentSend(workspace=tmp_path, received=given)
    assert request.to_pass_on == {AgentRole.TESTER: list(given)}
