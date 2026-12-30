"""The format of the messages, checked against the examples in the documentation."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from openfactory.messages import InvalidMessage, read_message, write_message

DOCS = Path(__file__).resolve().parents[3] / "docs" / "messages.md"
EXAMPLES = [
    json.loads(block)
    for block in re.findall(r"```json\n(.*?)```", DOCS.read_text(encoding="utf-8"), re.DOTALL)
]


def _example(type_: str, **changes) -> dict:
    """The page's last example of a type, with some fields replaced."""
    return {**next(item for item in reversed(EXAMPLES) if item["type"] == type_), **changes}


def _errors(message: object) -> list[str]:
    with pytest.raises(InvalidMessage) as refused:
        read_message(json.dumps(message))
    return refused.value.errors


def _paths(value: object, path: tuple = ()):
    """Every object inside a message, with where it is."""
    if isinstance(value, dict):
        yield path, value
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for key, item in items:
        if isinstance(item, dict | list):
            yield from _paths(item, (*path, key))


def test_the_page_has_an_example_of_everything() -> None:
    assert {item["type"] for item in EXAMPLES} == {
        "task", "question", "answer", "result", "plan", "commit"
    }  # fmt: skip
    kinds = {problem["kind"] for item in EXAMPLES for problem in item.get("problems", [])}
    assert kinds == {"quality", "code", "conflict", "remark", "violation"}


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda item: item["type"])
def test_a_message_is_the_same_after_writing_and_reading(example: dict) -> None:
    message = read_message(json.dumps(example))
    written = write_message(message)
    # Every field, also the empty ones, and none added or renamed.
    assert json.loads(written) == example
    assert list(json.loads(written))[:4] == ["type", "step", "from", "time"]
    assert read_message(written) == message


@pytest.mark.parametrize("example", EXAMPLES, ids=lambda item: item["type"])
def test_every_missing_or_unknown_field_is_named(example: dict) -> None:
    for path, _ in list(_paths(example)):
        place = "".join(f"[{p}]" if isinstance(p, int) else f".{p}" for p in path)
        for field in [*_at(example, path), "extra"]:
            broken = json.loads(json.dumps(example))
            target = _at(broken, path)
            if field in target:
                del target[field]
            else:
                target[field] = 1
            named = f"{place}.{field}".removeprefix(".")
            assert any(error.startswith(f"{named}: ") for error in _errors(broken)), named


def _at(value, path: tuple):
    for part in path:
        value = value[part]
    return value


def test_text_becomes_lines_that_agents_can_read() -> None:
    long = "x" * 3100
    message = read_message(json.dumps(_example("commit", message=f"One\r\n\r\n{long}\n")))
    assert message.message == ["One", "", "x" * 1500, "x" * 1500, "x" * 100]
    assert read_message(write_message(message)) == message


@pytest.mark.parametrize(
    ("message", "error"),
    [
        (_example("commit", title="Two\nlines"), "title: must be one line"),
        (_example("commit", title=" "), "title: must be one line"),
        (_example("commit", description=["", " "]), "description: must not be blank"),
        (_example("commit", version="huge"), "version: "),
        (_example("commit", step="9"), "step: "),
        (_example("commit", time="2026-12-30T17:30:00"), "time: "),
        (_example("commit", **{"from": "tester"}), "from: "),
        (_example("result", **{"from": "human"}), "from: must be one of factory, "),
        (_example("result", type="report"), "type: must be one of "),
        (_example("result", problems=[{"kind": "test"}]), "problems[0].kind: must be one of "),
        (_example("result", problems=[]), "problems: a failed result needs"),
        (_example("result", problems=_example("result")["problems"][:1] * 2), "problems: '12.1' "),
        (_example("task", to=None), "to: "),
        (_example("task", **{"from": "human"}), "to: "),
        (_example("task", requirements=[]), "requirements: "),
        (_example("question", recommendation="Maybe"), "recommendation: "),
        (_example("answer", choice=None, text=[]), "choice: "),
        (_example("plan", tasks=[]), "tasks: "),
    ],
)
def test_a_wrong_value_is_refused_with_its_field(message: dict, error: str) -> None:
    (told,) = _errors(message)
    assert told.startswith(error)


def test_a_plan_depends_only_on_its_own_tasks() -> None:
    first, second = _example("plan")["tasks"]
    for goal in ("Something else", second["goal"]):
        broken = _example("plan", tasks=[first, {**second, "depends_on": [goal]}])
        assert _errors(broken) == [
            f"tasks[1].depends_on: {goal!r} is not the goal of another task"
        ]


def test_only_a_pull_request_has_a_state() -> None:
    commit = {"kind": "commit", "value": "9c1d2e3", "url": None, "state": "open"}
    pull_request = {**commit, "kind": "pull_request", "state": None}
    for reference in (commit, pull_request):
        (told,) = _errors(_example("result", references=[reference]))
        assert told.startswith("references[0]: ")


def test_a_command_without_exit_code_zero_failed() -> None:
    result = next(item for item in EXAMPLES if item.get("commands"))
    (command,) = result["commands"]
    for exit_code, succeeded in ((0, True), (1, False), (None, False)):
        entry = {**command, "exit_code": exit_code}
        # A result that names a failed command needs no other problem.
        message = {**result, "commands": [entry], "status": "ok" if succeeded else "failed"}
        assert read_message(json.dumps(message)).commands[0].succeeded is succeeded


@pytest.mark.parametrize("text", ["", "{oops", "[]", "null", '{"step": 1}'])
def test_what_is_no_message_is_refused(text: str) -> None:
    with pytest.raises(InvalidMessage):
        read_message(text)
