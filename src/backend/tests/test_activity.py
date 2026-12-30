"""What the harnesses' output becomes in the activity of a step."""

import json
from pathlib import Path

import pytest

from openfactory.activity import Activity, read_activity
from openfactory.harnesses import HARNESSES
from openfactory.harnesses.base import Event, ToolResult, ToolUse
from openfactory.models import ModelChoice
from openfactory.steps import StepFolders


def _claude(kind: str, *blocks: dict) -> Event:
    line = json.dumps({"type": kind, "message": {"content": list(blocks)}})
    return HARNESSES["claude-code"].read(line)


def _opencode(**state) -> Event:
    part = {"type": "tool", "callID": "c1", "tool": "read", "state": state}
    return HARNESSES["opencode"].read(json.dumps({"type": "tool_use", "part": part}))


def test_claude_thinking_is_kept_apart_from_what_it_says() -> None:
    event = _claude(
        "assistant", {"type": "thinking", "thinking": "Weighing"}, {"type": "text", "text": "Hello"}
    )
    assert (event.thinking, event.text, event.tools) == ("Weighing", "Hello", ())


def test_claude_tool_calls_and_results_belong_together() -> None:
    called = _claude(
        "assistant",
        {"type": "tool_use", "id": "1", "name": "Read", "input": {"file_path": "a.py"}},
        {"type": "tool_use", "id": "2", "name": "Grep", "input": {"pattern": "x"}},
    )
    assert called.tools == (
        ToolUse("1", "Read", {"file_path": "a.py"}),
        ToolUse("2", "Grep", {"pattern": "x"}),
    )
    answered = _claude(
        "user",
        {"type": "tool_result", "tool_use_id": "1", "content": "x = 1"},
        {
            "type": "tool_result",
            "tool_use_id": "2",
            "content": [{"type": "text", "text": "no"}, {"type": "text", "text": "access"}],
            "is_error": True,
        },
    )
    assert answered.results == (ToolResult("1", "x = 1"), ToolResult("2", "no\naccess", failed=True))
    # What the user's side of the conversation says is not the agent's.
    assert _claude("user", {"type": "text", "text": "the prompt"}) == Event()


@pytest.mark.parametrize(
    ("state", "result"),
    [
        ({"status": "completed", "output": "x = 1"}, ToolResult("c1", "x = 1")),
        ({"status": "error", "error": "denied"}, ToolResult("c1", "denied", failed=True)),
    ],
)
def test_opencode_reports_a_call_with_its_result(state: dict, result: ToolResult) -> None:
    event = _opencode(input={"filePath": "a.py"}, **state)
    assert event.tools == (ToolUse("c1", "read", {"filePath": "a.py"}),)
    assert event.results == (result,)


def test_a_step_keeps_its_activity_with_the_attempt_and_the_human(tmp_path: Path) -> None:
    steps = StepFolders(tmp_path)
    steps.begin("run_1", "tester")
    steps.note("run_1", Activity(kind="action", text="Busy"))
    steps.begin_attempt("run_1", ModelChoice(account="opencode", model="m"))
    steps.note("run_1", Activity(kind="tool_call", call="1", tool="read", input={"path": "a.py"}))
    steps.wait("run_1")
    steps.begin("run_1", "tester")
    steps.end("run_1", "done")
    steps.begin("run_1", "checks")

    entries = steps.activity("run_1", 1)
    assert [(entry.kind, entry.attempt) for entry in entries] == [
        ("action", None),
        ("tool_call", 1),
        ("asked", 1),
        ("answered", 1),
    ]
    assert steps.activity("run_1", 2) == []


def test_a_line_says_only_what_there_is_and_a_broken_one_is_skipped() -> None:
    entry = Activity(kind="message", text="two\nlines \u2028 one entry")
    assert set(json.loads(entry.line())) == {"time", "kind", "text"}
    assert read_activity(entry.line() + '{"time": "2026-') == [entry]
