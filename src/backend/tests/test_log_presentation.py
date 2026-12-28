"""Agent activity as the run log receives it.

The helpers are located by name, so the tests do not depend on which module
of the package holds them.
"""

import importlib
import json
import re
from pathlib import Path

import pytest

import openfactory
from openfactory.harnesses import HARNESSES


def _find(name: str):
    root = Path(openfactory.__file__).parent
    definition = re.compile(rf"^(?:async def|def|class) {name}\b", re.MULTILINE)
    for path in sorted(root.rglob("*.py")):
        if definition.search(path.read_text(encoding="utf-8")):
            parts = path.relative_to(root).with_suffix("").parts
            module = ".".join(("openfactory", *parts)).removesuffix(".__init__")
            return getattr(importlib.import_module(module), name)
    raise AssertionError(f"openfactory defines no {name}")


def _claude(*blocks: dict):
    line = json.dumps({"type": "assistant", "message": {"content": list(blocks)}})
    return HARNESSES["claude-code"].read(line)


def test_an_event_without_activity_has_no_thinking_and_no_tools() -> None:
    event = _claude({"type": "text", "text": "Hello"})
    assert (event.thinking, event.tools) == ("", ())


def test_claude_thinking_is_kept_apart_from_the_answer() -> None:
    event = _claude({"type": "thinking", "thinking": "Weighing options"})
    assert (event.thinking, event.text) == ("Weighing options", "")


def test_claude_tool_uses_are_read_in_order() -> None:
    event = _claude(
        {"type": "tool_use", "id": "1", "name": "Read", "input": {"file_path": "a.py"}},
        {"type": "tool_use", "id": "2", "name": "Grep", "input": {"pattern": "x"}},
    )
    assert [(tool.name, tool.input) for tool in event.tools] == [
        ("Read", {"file_path": "a.py"}),
        ("Grep", {"pattern": "x"}),
    ]


def test_a_tool_use_holds_its_name_and_input() -> None:
    tool = _find("ToolUse")("Read", {"file_path": "a.py"})
    assert (tool.name, tool.input) == ("Read", {"file_path": "a.py"})


@pytest.mark.parametrize(
    ("text", "kept"),
    [
        ("", ""),
        ('OPENFACTORY_RESULT: {"status":"done"}', ""),
        ('All done.\nOPENFACTORY_RESULT: {"status":"done"}', "All done."),
        ('All done.\nOPENFACTORY_RESULT: {"status":"done"}\n', "All done."),
    ],
)
def test_a_trailing_result_line_is_removed(text: str, kept: str) -> None:
    assert _find("_without_result_line")(text).strip() == kept


def test_a_result_line_mentioned_midway_is_kept() -> None:
    text = "End with an\nOPENFACTORY_RESULT: line.\nThen stop."
    assert _find("_without_result_line")(text).strip() == text


PAYLOAD = 'OPENFACTORY_RESULT: {"status":"done","summary":"Raised x"}'


def test_a_final_payload_line_leaves_the_prose_before_it() -> None:
    text = f"Raised the limit.\n{PAYLOAD}"
    assert _find("_without_result_line")(text).strip() == "Raised the limit."


def test_a_final_fenced_payload_is_removed_with_its_block() -> None:
    text = f"Raised the limit.\n```json\n{PAYLOAD}\n```"
    assert _find("_without_result_line")(text).strip() == "Raised the limit."


def test_a_payload_followed_by_prose_is_removed() -> None:
    kept = _find("_without_result_line")(f"Before it.\n{PAYLOAD}\nAfter it.")
    assert "Before it." in kept
    assert "After it." in kept
    assert "OPENFACTORY_RESULT" not in kept
    assert "Raised x" not in kept


@pytest.mark.parametrize(
    "text",
    [
        "The answer ends with this.\nOPENFACTORY_RESULT: followed by the verdict",
        'An example.\nOPENFACTORY_RESULT: {"summary":"no verdict"}',
        'An example.\n```json\nOPENFACTORY_RESULT: {"summary":"no verdict"}\n```',
    ],
    ids=["words", "object-without-status", "fence-without-status"],
)
def test_text_that_is_no_payload_is_kept(text: str) -> None:
    assert _find("_without_result_line")(text).strip() == text


@pytest.mark.parametrize("length", [0, 1999, 2000])
def test_input_up_to_the_limit_is_not_clipped(length: int) -> None:
    value = "x" * length
    assert _find("_clipped")({"content": value}) == {"content": value}


def test_input_over_the_limit_is_clipped() -> None:
    clipped = _find("_clipped")({"content": "x" * 2000 + "y" * 500, "limit": 5})
    assert clipped["content"].startswith("x" * 2000)
    assert "y" not in clipped["content"]
    assert len(clipped["content"]) < 2100
    assert clipped["limit"] == 5


@pytest.mark.parametrize("arguments", [None, {}])
def test_missing_input_clips_to_an_empty_mapping(arguments: object) -> None:
    assert _find("_clipped")(arguments) == {}


def test_a_tool_message_names_its_target() -> None:
    assert _find("_tool_message")("Read", {"file_path": "src/a.py"}) == "Read: src/a.py"


def test_a_tool_message_without_a_target_is_the_tool() -> None:
    assert _find("_tool_message")("Read", {}) == "Read"
