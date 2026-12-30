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
