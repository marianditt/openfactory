"""The harness adapters: one contract, checked for every program.

Whatever runs a round, the role may do the same things, a repository cannot
steer it, and a used-up allowance or an ended sign-in is recognized.
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from openfactory.harnesses import HARNESSES, REPO_FILES
from openfactory.harnesses.base import (
    ACCOUNT,
    BULK_TOOL,
    LAYOUT_TOOL,
    Access,
    Harness,
    expand_braces,
)

WRITER = Access(
    writes=True,
    hidden=("tests/**", "**/*.test.{ts,tsx}"),
    memory="run/memory.md",
    tools=(BULK_TOOL, "send_result"),
)
READER = Access(writes=False, hidden=(), memory="run/memory.md")

SIGNED_OUT = {
    "opencode": '{"type":"error","error":{"type":"provider.auth","message":"no","status":401}}',
    "claude-code": '{"type":"assistant","error":"authentication_failed","message":{"content":[]}}',
}
ANSWERS = {
    "opencode": '{"type":"text","part":{"type":"text","text":"Hello"}}',
    "claude-code": '{"type":"assistant","message":{"content":[{"type":"text","text":"Hello"}]}}',
}


def _used_up(name: str) -> str:
    """What the program prints when its allowance is used up for one more hour."""
    if name == "opencode":
        return (
            '{"type":"error","error":{"type":"provider.free-limit","message":"Free usage exceeded",'
            '"status":429,"retryAfterMs":3600000}}'
        )
    resets_at = (datetime.now(UTC) + timedelta(hours=1)).timestamp()
    return (
        '{"type":"rate_limit_event","rate_limit_info":{"status":"rejected",'
        f'"resetsAt":{resets_at}}}}}'
    )


@pytest.fixture(params=sorted(HARNESSES))
def harness(request: pytest.FixtureRequest) -> Harness:
    return HARNESSES[request.param]


def test_an_answer_is_read_as_text(harness: Harness) -> None:
    event = harness.read(ANSWERS[harness.name])
    assert (event.text, event.error, event.limit, event.signed_out) == ("Hello", "", None, False)


def test_a_used_up_allowance_is_a_limit_with_its_end(harness: Harness) -> None:
    limit = harness.read(_used_up(harness.name)).limit
    assert limit is not None
    assert limit.resets_at is not None
    assert timedelta(minutes=59) < limit.resets_at - datetime.now(UTC) <= timedelta(hours=1)


def test_an_ended_sign_in_is_not_a_limit(harness: Harness) -> None:
    event = harness.read(SIGNED_OUT[harness.name])
    assert event.signed_out
    assert event.limit is None


@pytest.mark.parametrize("line", ["", "not json", "[]", "null", '{"type":"other"}', '{"type":1}'])
def test_other_output_is_ignored(harness: Harness, line: str) -> None:
    event = harness.read(line)
    assert (event.text, event.error, event.limit, event.signed_out) == ("", "", None, False)


def test_an_answer_that_mentions_a_limit_is_not_one(harness: Harness) -> None:
    """Limits were once found by searching the text, so talking about one was enough."""
    line = ANSWERS[harness.name].replace("Hello", "Handle rate limit 429 and 401 unauthorized")
    event = harness.read(line)
    assert event.limit is None
    assert not event.signed_out


def test_a_role_gets_its_own_factory_tools_and_no_others(harness: Harness) -> None:
    writer = json.dumps(harness.files(WRITER))
    account_check = json.dumps(harness.files(READER))
    layout = json.dumps(harness.files(replace(READER, tools=(LAYOUT_TOOL, "send_task"))))
    assert "factory-tools" in writer
    assert harness.tool_name("send_result") in writer
    assert harness.tool_name(LAYOUT_TOOL) not in writer
    assert "factory-tools" not in account_check
    # Allowed and started, and it opens no file for editing.
    assert "factory-tools" in layout
    assert harness.tool_name(LAYOUT_TOOL) in layout
    assert harness.tool_name("send_task") in layout
    assert BULK_TOOL not in layout
    assert "/workspace/**" not in layout.replace("Read(//workspace/**)", "")


def test_the_account_storage_and_hidden_files_are_denied(harness: Harness) -> None:
    files = json.dumps(harness.files(WRITER))
    assert f"{ACCOUNT}/**" in files
    assert "tests/**" in files
    # The programs' globs know no alternation: it would silently deny nothing.
    assert "**/*.test.ts" in files
    assert "**/*.test.tsx" in files
    assert "{ts,tsx}" not in files


def test_a_round_starts_and_continues_one_conversation(harness: Harness) -> None:
    """The program names it, because one gateway refuses names that others made."""
    first = harness.command(model="m", session="", prompt="go")
    assert not [item for item in first if "session" in item or item == "--resume"]
    assert {"m", "go"} <= set(first)
    key = {"opencode": "sessionID", "claude-code": "session_id"}[harness.name]
    named = harness.read(json.dumps({**json.loads(ANSWERS[harness.name]), key: "ses_1"})).session
    again = harness.command(model="m", session=named, prompt="go")
    assert [item for item in again if item not in first][-1] == "ses_1"


def test_every_program_only_reaches_its_own_hosts(harness: Harness) -> None:
    assert harness.hosts
    assert all("*" not in host and "/" not in host for host in harness.hosts)


def test_no_program_updates_itself_or_reads_the_repositorys_settings(harness: Harness) -> None:
    assert harness.repo_files <= REPO_FILES
    everything = json.dumps([harness.environment, harness.files(WRITER)])
    everything += " ".join(harness.command(model="m", session="s", prompt="p"))
    assert {
        "opencode": '"OPENCODE_CONFIG_PROJECT_DISABLE": "1"',
        "claude-code": "--strict-mcp-config",
    }[harness.name] in everything
    assert {"opencode": "disable", "claude-code": "DISABLE_AUTOUPDATER"}[harness.name] in everything


def test_claude_never_asks_and_loads_no_other_settings() -> None:
    harness = HARNESSES["claude-code"]
    command = harness.command(model="opus", session="s", prompt="p")
    assert command[command.index("--setting-sources") + 1] == ""
    assert command[command.index("--tools") + 1] == "Read,Edit,Write,Glob,Grep"
    settings = json.loads(harness.files(READER)["settings.json"])
    assert settings["permissions"]["defaultMode"] == "dontAsk"
    assert settings["permissions"]["allow"] == [
        "Read(//workspace/**)",
        "Edit(//workspace/run/memory.md)",
    ]


def test_claude_reports_how_much_of_the_allowance_is_used() -> None:
    event = HARNESSES["claude-code"].read(
        '{"type":"rate_limit_event","rate_limit_info":{"status":"allowed","resetsAt":1798326064,'
        '"unifiedWindows":{"five_hour":{"utilization":0.4,"resetsAt":1798326064}}}}'
    )
    assert event.limit is None
    assert [(usage.window, usage.used) for usage in event.usage] == [("5-hour limit", 0.4)]


def test_opencode_denies_every_tool_it_was_not_given() -> None:
    config = json.loads(HARNESSES["opencode"].files(READER)["opencode.json"])
    assert config["permissions"][0] == {"action": "*", "resource": "*", "effect": "deny"}
    allowed = {rule["action"] for rule in config["permissions"] if rule["effect"] == "allow"}
    assert allowed == {"read", "glob", "grep", "edit"}
    edits = [rule for rule in config["permissions"] if rule["action"] == "edit"]
    assert edits == [{"action": "edit", "resource": "run/memory.md", "effect": "allow"}]


def test_opencode_marks_the_free_models() -> None:
    models = HARNESSES["opencode"].models(
        "opencode/big-pickle\nopencode/claude-opus-5\nopencode-go/glm-5.4\nother/x\n\nnoise\n"
    )
    assert [(model.id, bool(model.note)) for model in models] == [
        ("opencode/big-pickle", True),
        ("opencode/claude-opus-5", False),
        ("opencode-go/glm-5.4", False),
    ]


def test_the_status_output_decides_whether_an_account_is_signed_in() -> None:
    claude, opencode = HARNESSES["claude-code"], HARNESSES["opencode"]
    assert claude.signed_in(0, '{"loggedIn": true}')
    assert not claude.signed_in(1, '{"loggedIn": false}')
    assert not claude.signed_in(0, "garbage")
    assert opencode.signed_in(0, '[{"provider":"opencode"}]')
    assert not opencode.signed_in(0, "[]")
    assert not opencode.signed_in(1, "")


def test_braces_expand_to_one_glob_each() -> None:
    assert expand_braces("a/{b,c{d,e}}/*") == ["a/b/*", "a/cd/*", "a/ce/*"]
    assert expand_braces("plain") == ["plain"]
    assert expand_braces("open{a,b") == ["open{a,b"]
