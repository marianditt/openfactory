"""The tools agents hand in their messages with: formats, completion, and errors."""

import json
from pathlib import Path

import pytest

from openfactory.agents.base import AgentSend
from openfactory.agents.tools import MESSAGE_TOOLS, complete
from openfactory.checks import CheckResult, GateOutcome
from openfactory.factory_results import checks_result, quality_result
from openfactory.lint_output import CodeFinding
from openfactory.messages import Commit, InvalidMessage, Message, Plan, Question, Result, Task
from openfactory.models import AgentRole
from openfactory.quality import Finding, QualityOutcome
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

REPO_ROOT = Path(__file__).resolve().parents[3]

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


def _request(step: int, received: dict[str, Message] | None = None) -> AgentSend:
    workspace = REPO_ROOT / "fixtures" / "demo-repo"
    return AgentSend(workspace=workspace, step=step, received=received or {})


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

    message = complete(role, name, given, _request(7))
    assert isinstance(message, kind)
    assert (message.step, message.from_) == (7, role)
    assert message.time


def test_problems_get_their_number_and_their_receiver() -> None:
    _, given = plan_rejection("Name the error")
    given = {**given, "problems": given["problems"] * 2}
    message = complete(AgentRole.PLAN_REVIEWER, "send_result", given, _request(4))
    assert [(item.id, item.kind, item.for_) for item in message.problems] == [
        ("4.1", "remark", "planner"),
        ("4.2", "remark", "planner"),
    ]


def test_a_task_answers_the_open_question_of_its_receiver_alone() -> None:
    asked = complete(AgentRole.TESTER, *question("Which one?"), _request(3))
    request = _request(4, {"0003-tester/out/question.json": asked})
    for role, answers in (("tester", 3), ("implementer", None)):
        task = complete(AgentRole.ORCHESTRATOR, *task_for(role, "Go on"), request)
        assert task.answers == answers


def _gate(source: str, test: str) -> AgentSend:
    """The orchestrator's round after the quality gate found one problem in each file."""
    findings = [
        Finding(
            analyzer="lizard",
            rule="complexity",
            file=file,
            line=3,
            code="def total(cart):\n    ...",
            message="Complexity is 14, the limit is 10.",
            fix="Split it.",
            fingerprint=file,
        )
        for file in (source, test)
    ]
    result = quality_result(8, QualityOutcome(findings))
    return _request(9, {"0008-quality/out/result.json": result})


def test_the_factory_copies_the_problems_a_task_names() -> None:
    request = _gate("src/demo/cart.py", "tests/test_cart.py")
    found = request.newest_result.problems
    for role, problem in zip(("implementer", "tester"), found, strict=True):
        call = task_for(role, "Simplify it", problems=[problem.id, problem.id])
        assert complete(AgentRole.ORCHESTRATOR, *call, request).problems == [problem]


def test_what_a_linter_found_can_be_passed_on_like_any_finding() -> None:
    lint = CheckResult(
        "lint",
        "ruff check .",
        "…",
        exit_code=1,
        findings=[
            CodeFinding("src/demo/cart.py", 3, "F401 unused", "F401"),
            CodeFinding("tests/test_cart.py", 1, "E1 odd", None),
        ],
    )
    result, _ = checks_result(8, GateOutcome([CheckResult("fmt", "fmt", "", exit_code=0), lint]))
    request = _request(9, {"0008-checks/out/result.json": result})
    call = task_for("implementer", "Clean up", problems=["8.1"])
    (problem,) = complete(AgentRole.ORCHESTRATOR, *call, request).problems
    assert (problem.kind, problem.check, problem.rule) == ("code", "lint", "F401")
    with pytest.raises(InvalidMessage, match=r"tests/test_cart\.py is not in"):
        complete(AgentRole.ORCHESTRATOR, *task_for("implementer", "x", problems=["8.2"]), request)


def test_a_task_names_only_known_problems_its_receiver_may_see() -> None:
    request = _gate("src/demo/cart.py", "tests/test_cart.py")
    given = finished("Tested")[1] | {
        "problems": [{"file": "src/demo/cart.py", "line": 1, "problem": "Odd", "expected": "Even"}]
    }
    suspicion = complete(AgentRole.TESTER, "send_result", given, _request(7))
    request.received["0007-tester/out/result.json"] = suspicion
    call = task_for("implementer", "Simplify it", problems=["8.1", "8.2", "7.1", "8.9"])
    with pytest.raises(InvalidMessage) as raised:
        complete(AgentRole.ORCHESTRATOR, *call, request)
    assert [error.split(": ")[0] for error in raised.value.errors] == [
        "problems[1]",
        "problems[2]",
        "problems[3]",
    ]
    assert "tests/test_cart.py is not in the implementer's view" in raised.value.errors[0]


def test_a_broken_manifest_can_still_be_repaired(tmp_path: Path) -> None:
    (tmp_path / "openfactory.yaml").write_text("apps: [", encoding="utf-8")
    request = _gate("src/demo/cart.py", "tests/test_cart.py")
    request = request.model_copy(update={"workspace": tmp_path})
    call = task_for("implementer", "Simplify it", problems=["8.1"])
    with pytest.raises(InvalidMessage, match=r"problems: .*openfactory\.yaml"):
        complete(AgentRole.ORCHESTRATOR, *call, request)
    repair = task_for("implementer", "Repair the manifest")
    assert complete(AgentRole.ORCHESTRATOR, *repair, request).problems == []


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
        complete(role, *call, _request(1))
    assert any(line.startswith(error) for line in raised.value.errors), raised.value.errors
