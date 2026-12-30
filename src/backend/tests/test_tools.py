"""The tools agents hand in their messages with: formats, completion, and errors."""

import json

import pytest

from openfactory.agents.tools import MESSAGE_TOOLS, complete
from openfactory.messages import Commit, InvalidMessage, Plan, Question, Result, Task
from openfactory.models import AgentRole
from openfactory.testing.agents import (
    DEMO_PLAN,
    approval,
    commit_call,
    finished,
    plan_rejection,
    question,
    question_to_human,
    rejection,
    task_for,
)

_VALID = [
    (AgentRole.ORCHESTRATOR, task_for("tester", "Test it"), Task),
    (AgentRole.ORCHESTRATOR, commit_call("Add it"), Commit),
    (AgentRole.ORCHESTRATOR, question_to_human("Which one?"), Question),
    (AgentRole.TESTER, finished("Tested it"), Result),
    (AgentRole.TESTER, question("Which one?"), Question),
    (AgentRole.IMPLEMENTER, finished("Built it"), Result),
    (AgentRole.IMPLEMENTATION_REVIEWER, approval(), Result),
    (AgentRole.IMPLEMENTATION_REVIEWER, rejection({"tester": "Cover it"}), Result),
    (AgentRole.PLANNER, ("send_plan", DEMO_PLAN), Plan),
    (AgentRole.PLAN_REVIEWER, plan_rejection("Name the error"), Result),
]


def _schema(role: AgentRole, name: str) -> dict:
    (tool,) = [tool for tool in MESSAGE_TOOLS[role] if tool.name == name]
    return tool.schema()


@pytest.mark.parametrize("role", list(AgentRole))
def test_a_format_stands_alone_and_describes_every_field(role: AgentRole) -> None:
    for tool in MESSAGE_TOOLS[role]:
        schema = tool.schema()
        text = json.dumps(schema)
        assert "$ref" not in text and "$defs" not in text
        assert schema["required"] == list(schema["properties"]) == list(tool.fields)
        assert schema["additionalProperties"] is False


@pytest.mark.parametrize(("role", "call", "kind"), _VALID)
def test_the_factory_completes_what_an_agent_hands_in(role, call, kind) -> None:
    name, given = call
    # What an agent writes is exactly what the format asks for.
    assert set(given) == set(_schema(role, name)["required"])

    message = complete(role, name, given, step=7)
    assert isinstance(message, kind)
    assert (message.step, message.from_) == (7, role)
    assert message.time


def test_problems_get_their_number_and_their_receiver() -> None:
    _, given = plan_rejection("Name the error")
    given = {**given, "problems": given["problems"] * 2}
    message = complete(AgentRole.PLAN_REVIEWER, "send_result", given, step=4)
    assert [(item.id, item.kind, item.for_) for item in message.problems] == [
        ("4.1", "remark", "planner"),
        ("4.2", "remark", "planner"),
    ]


def test_a_task_answers_the_open_question_of_its_receiver_alone() -> None:
    asked = complete(AgentRole.TESTER, *question("Which one?"), step=3)
    for role, answers in (("tester", 3), ("implementer", None)):
        task = complete(AgentRole.ORCHESTRATOR, *task_for(role, "Go on"), step=4, asked=asked)
        assert task.answers == answers


@pytest.mark.parametrize(
    ("role", "call", "error"),
    [
        (AgentRole.TESTER, ("send_commit", {}), "tool: must be one of send_result, ask"),
        (AgentRole.TESTER, ("send_result", {"summary": "Done"}), "problems: is missing"),
        (AgentRole.TESTER, ("send_result", {"summary": "Done", "problems": "none"}), "problems: "),
        (AgentRole.TESTER, ("send_result", {"summary": "Done", "problems": ["x"]}), "problems[0]"),
        (AgentRole.PLANNER, ("send_plan", {**DEMO_PLAN, "tasks": []}), "tasks: "),
        (AgentRole.IMPLEMENTATION_REVIEWER, rejection({}), "problems: "),
    ],
)
def test_an_error_names_the_field(role: AgentRole, call: tuple, error: str) -> None:
    with pytest.raises(InvalidMessage) as raised:
        complete(role, *call, step=1)
    assert any(line.startswith(error) for line in raised.value.errors), raised.value.errors
