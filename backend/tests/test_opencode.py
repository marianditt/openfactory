import json

from openfactory.agents.opencode import _error_message
from openfactory.opencode.bundle import parse_result


def test_extracts_ndjson_error_message() -> None:
    payload = {
        "type": "error",
        "error": {
            "type": "provider.auth",
            "message": "litellm.AuthenticationError: Invalid credential",
        },
    }
    assert _error_message(payload) == "litellm.AuthenticationError: Invalid credential"
    assert _error_message({"type": "text", "part": {"type": "text", "text": "hi"}}) is None
    assert _error_message({"type": "error", "error": "plain message"}) == "plain message"


def test_parses_json_event_stream() -> None:
    events = [
        {"type": "step_start", "part": {"type": "step-start"}},
        {
            "type": "text",
            "part": {
                "type": "text",
                "text": (
                    'OPENFACTORY_RESULT: {"status":"done","summary":"from ndjson",'
                    '"changed_files":["a.py"]}'
                ),
            },
        },
        {"type": "step_finish", "part": {"type": "step-finish"}},
    ]
    text = "\n".join(json.dumps(event) for event in events)
    result = parse_result(text)
    assert result.status == "done"
    assert result.summary == "from ndjson"
    assert result.changed_files == ["a.py"]
    assert "step_start" not in result.text


def test_parses_sentinel() -> None:
    text = 'Some output\nOPENFACTORY_RESULT: {"status":"question","question":"Which DB?"}'
    result = parse_result(text)
    assert result.status == "question"
    assert result.question == "Which DB?"


def test_parses_fenced_json_fallback() -> None:
    text = 'Done.\n```json\n{"status":"done","summary":"ok","changed_files":["a.py"]}\n```'
    result = parse_result(text)
    assert result.status == "done"
    assert result.summary == "ok"
    assert result.changed_files == ["a.py"]


def test_degrades_to_prose() -> None:
    done = parse_result("Implemented it.")
    assert done.status == "done"
    assert done.summary == "Implemented it."
