import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from openfactory.agents.base import AgentHandle, ConflictReport
from openfactory.agents.opencode import (
    OpenCodeAgent,
    conflict_prompt,
    draft_prompt,
    fix_prompt,
    implement_prompt,
    recode_prompt,
    redraft_prompt,
    retest_prompt,
    review_prompt,
)
from openfactory.agents.runtime import (
    SESSION_MOUNT,
    AgentRuntime,
    looks_like_auth_failure,
    looks_rate_limited,
)
from openfactory.config import Settings
from openfactory.opencode.bundle import (
    DEFAULT_DRAFTER_SKILL,
    DEFAULT_IMPLEMENTER_SKILL,
    DEFAULT_PLANNER_SKILL,
    DEFAULT_REVIEWER_SKILL,
    DEFAULT_TESTER_SKILL,
    FACTORY_AGENT_SKILLS,
    agent_skill,
    parse_result,
    workspace_fs_plugin_source,
    write_bundle,
)
from openfactory.sandbox.docker import SandboxResult
from openfactory.testing import FakeAgent, FakePlannerAgent
from openfactory.tokens import GatewayKey


def test_extracts_ndjson_error_message() -> None:
    from openfactory.agents.opencode import _error_message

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


def test_parses_the_drafted_plan() -> None:
    text = (
        'OPENFACTORY_RESULT: {"status":"done","summary":"Drafted the plan",'
        '"implementation_plan":{"goal":"Add a report module","interfaces":'
        '[{"signature":"def describe() -> str","contract":"Returns a summary.",'
        '"location":"src/demo/factory_report.py"}],'
        '"acceptance_criteria":["describe() mentions OpenFactory"],'
        '"steps":["Add the module"],"known_bugs":[]}}'
    )
    result = parse_result(text)
    assert result.status == "done"
    assert result.summary == "Drafted the plan"
    # The plan rides through as-is; the draft node validates it whole.
    plan = result.implementation_plan
    assert plan is not None
    assert plan["goal"] == "Add a report module"
    assert plan["interfaces"][0]["location"] == "src/demo/factory_report.py"
    assert plan["steps"] == ["Add the module"]
    assert plan["known_bugs"] == []
    # Omitted means omitted, not emptied.
    assert "pseudo_code" not in plan


def test_an_unshaped_drafted_plan_degrades_to_none() -> None:
    # A non-object plan field is dropped here; the draft node fails the run
    # loudly on the missing shape instead of implementing against it.
    result = parse_result(
        'OPENFACTORY_RESULT: {"status":"done","implementation_plan":"trust me"}'
    )
    assert result.status == "done"
    assert result.implementation_plan is None


def test_parses_fenced_json_fallback() -> None:
    text = 'Done.\n```json\n{"status":"done","summary":"ok","changed_files":["a.py"]}\n```'
    result = parse_result(text)
    assert result.status == "done"
    assert result.summary == "ok"
    assert result.changed_files == ["a.py"]


def test_parses_the_planner_plan() -> None:
    # The planner's result carries the structured plan; only shaped items
    # survive parsing, and the plan workflow validates the rest.
    text = (
        'Plan ready.\nOPENFACTORY_RESULT: {"status":"done",'
        '"goal_title":"Add reporting","plan":"1. Add the module.",'
        '"items":[{"title":"Add a report","contribution":"Add factory_report.py"},'
        '"junk","not-a-dict"]}'
    )
    result = parse_result(text)
    assert result.status == "done"
    assert result.goal_title == "Add reporting"
    assert result.plan == "1. Add the module."
    assert result.items == [
        {"title": "Add a report", "contribution": "Add factory_report.py"}
    ]


def test_degrades_to_prose() -> None:
    done = parse_result("Implemented it.")
    assert done.status == "done"
    assert done.summary == "Implemented it."


def test_prompts_carry_the_result_protocol() -> None:
    implement = implement_prompt("Add a feature", "Yes please", "Files:\n- a.py")
    assert "Add a feature" in implement
    assert "Yes please" in implement
    assert "OPENFACTORY_RESULT" in implement
    # The prompt frames the round; the policies live in the skill alone.
    assert "Do not run static checks" not in implement
    # The one boundary the frame itself carries: the tests are not the
    # implementer's to touch.
    assert "The tests are the tester's" in implement

    fix = fix_prompt('Check "lint" failed:\nE501')
    assert "static checks" in fix.lower()
    assert "E501" in fix
    assert "without breaking the original task" in fix
    assert "re-run after your reply" in fix
    assert "OPENFACTORY_RESULT" in fix
    # The fix round states what its report is and is not.
    assert "reduced to your view" in fix
    assert "raw tool output never appear" in fix
    assert "instead of guessing" in fix


def test_plan_prompt_carries_the_interview_contract() -> None:
    from openfactory.agents.opencode import plan_prompt

    first = plan_prompt("A reporting feature", None, "Files:\n- a.py")
    assert "A reporting feature" in first
    assert "No answer yet" in first
    assert "continues an interview" in first
    assert "OPENFACTORY_RESULT" in first
    # The interview and plan rules live in the planner's skill, not here.
    assert "ask exactly one focused question" not in first
    assert "cluster" not in first.lower()

    second = plan_prompt("A reporting feature", "Target the demo area", "Files:\n- a.py")
    assert "Target the demo area" in second
    assert "continues an interview" in second


def test_draft_prompt_carries_the_drafting_contract() -> None:
    first = draft_prompt("A reporting feature", None, "Files:\n- a.py")
    assert "A reporting feature" in first
    assert "Draft the implementation plan" in first
    assert "No answer yet" in first
    assert "continues the session" in first
    assert "OPENFACTORY_RESULT" in first
    # The plan's shape lives in the drafter's skill, not here.
    assert "implementation_plan" not in first

    resumed = draft_prompt("A reporting feature", "Target the demo area", "Files:\n- a.py")
    assert "Target the demo area" in resumed
    assert "continues the session" in resumed


def test_implement_prompt_carries_the_drafted_plan() -> None:
    plan = {
        "goal": "Add a report module",
        "interfaces": [
            {
                "signature": "def describe() -> str",
                "contract": "Returns a short summary; never raises.",
                "location": "src/demo/factory_report.py",
            }
        ],
        "acceptance_criteria": ["describe() mentions OpenFactory"],
        "steps": ["Add the module", "Cover it with a test"],
        "known_bugs": ["describe() drops the task context"],
        "pseudo_code": "def describe(): return TASK",
    }
    # A single-line repo context, because `dedent` strips the template's
    # indent only when every line shares it — a multi-line context keeps
    # its continuation lines at column zero and the whole prompt stays
    # indented, the pre-existing behavior of every prompt here.
    prompt = implement_prompt("Add a report", None, "Files: a.py", plan)

    # The whole validated plan rides the prompt, marked guidance-only where
    # the implementer may deviate from it.
    assert "<implementation_plan>" in prompt
    assert "Goal: Add a report module" in prompt
    assert "def describe() -> str (src/demo/factory_report.py)" in prompt
    assert "contract: Returns a short summary; never raises." in prompt
    assert "Acceptance criteria:" in prompt
    assert "describe() mentions OpenFactory" in prompt
    assert "Steps:" in prompt
    assert "Known bugs to cover with regression tests:" in prompt
    assert "describe() drops the task context" in prompt
    assert "guidance only" in prompt
    assert "def describe(): return TASK" in prompt
    # The plan block dedents with the template: it never carries an indent
    # of its own, and its content follows the prompt's own margin.
    assert "        <implementation_plan>" not in prompt
    assert "\nGoal: Add a report module\n" in prompt
    assert "\ndef describe(): return TASK\n" in prompt
    # The plan block sits between the task and the repository context.
    assert prompt.index("<task>") < prompt.index("<implementation_plan>")
    assert prompt.index("<implementation_plan>") < prompt.index("<repository_context>")

    # A plan-less round is unchanged: no empty plan block appears.
    plain = implement_prompt("Add a report", None, "Files:\n- a.py")
    assert "<implementation_plan>" not in plain
    assert "Focus on the implementation" in plain


def test_tester_prompt_carries_the_plan_as_the_prompt() -> None:
    # Imported locally, like the planner's prompt test: a module-level
    # import would put a `test*`-named function into this module's
    # namespace, and pytest would collect the prompt itself as a test.
    from openfactory.agents.opencode import tester_prompt

    plan = {
        "goal": "Add a report module",
        "interfaces": [
            {
                "signature": "def describe() -> str",
                "contract": "Returns a short summary; never raises.",
                "location": "src/demo/factory_report.py",
            }
        ],
        "acceptance_criteria": ["describe() mentions OpenFactory"],
        "steps": ["Add the module", "Cover it with a test"],
        "known_bugs": ["describe() drops the task context"],
        "pseudo_code": "def describe(): return TASK",
    }
    # A single-line repo context, because `dedent` strips the template's
    # indent only when every line shares it (see the implementer's test).
    task = "This task wording stays with the drafter"
    prompt = tester_prompt(task, None, "Files: a.py", plan)

    # The drafter's plan is the whole input: rendered whole, guidance
    # marked, and the task wording that produced it never crossing.
    assert "Write the tests that would falsify" in prompt
    assert "<implementation_plan>" in prompt
    assert "Goal: Add a report module" in prompt
    assert "def describe() -> str (src/demo/factory_report.py)" in prompt
    assert "describe() mentions OpenFactory" in prompt
    assert "Known bugs to cover with regression tests:" in prompt
    assert "def describe(): return TASK" in prompt
    assert task not in prompt
    # The frame names the one boundary this round carries: only the
    # declared test paths are in this session's view.
    assert "Only the declared test paths are in your view" in prompt
    assert "OPENFACTORY_RESULT" in prompt
    # The plan block dedents with the template: it never carries an indent
    # of its own, and it sits before the repository context.
    assert "        <implementation_plan>" not in prompt
    assert "\nGoal: Add a report module\n" in prompt
    assert prompt.index("<implementation_plan>") < prompt.index("<repository_context>")

    # A clarification answer reaches the tester's own resumed round.
    resumed = tester_prompt(task, "Cover the demo module", "Files: a.py", plan)
    assert "Cover the demo module" in resumed
    # A plan-less round keeps the frame without an empty plan block.
    plain = tester_prompt(task, None, "Files:\n- a.py")
    assert "<implementation_plan>" not in plain
    assert "Write the tests that would falsify" in plain


def test_review_prompt_ranks_the_task_over_the_plan() -> None:
    plan = {
        "goal": "Add a report module",
        "interfaces": [
            {
                "signature": "def describe() -> str",
                "contract": "Returns a short summary; never raises.",
                "location": "src/demo/factory_report.py",
            }
        ],
        "acceptance_criteria": ["describe() mentions OpenFactory"],
        "steps": ["Add the module", "Cover it with a test"],
        "known_bugs": ["describe() drops the task context"],
        "pseudo_code": "def describe(): return TASK",
    }
    diff = "diff --git a/src/demo/factory_report.py b/src/demo/factory_report.py"
    # A single-line repo context, because `dedent` strips the template's
    # indent only when every line shares it (see the implementer's test).
    prompt = review_prompt("Add a report", None, "Files: a.py", plan, diff)

    # The judged round: the authoritative prompt, the plan as context, the
    # diff, the repository, and the answer's slot.
    assert "Judge the following change production-ready." in prompt
    assert "<task>" in prompt
    assert "Add a report" in prompt
    assert "<diff>" in prompt
    assert diff in prompt
    assert "<repository_context>" in prompt
    assert "Files: a.py" in prompt
    assert "No clarification was needed." in prompt
    # The whole plan rides along, rendered — and the one ranking the frame
    # states: the task is authoritative, the plan is context only.
    assert "<implementation_plan>" in prompt
    assert "Goal: Add a report module" in prompt
    assert "The task is authoritative" in prompt
    assert "context only" in prompt
    # The verdict shapes live in the reviewer's skill, not here.
    assert "approved" not in prompt
    assert "feedback" not in prompt
    assert "OPENFACTORY_RESULT" in prompt
    # The plan block dedents with the template and sits between the task
    # and the diff.
    assert "        <implementation_plan>" not in prompt
    assert prompt.index("<task>") < prompt.index("<implementation_plan>")
    assert prompt.index("<implementation_plan>") < prompt.index("<diff>")

    # A plan-less round, an empty diff, and an answer each keep the frame.
    plain = review_prompt("Add a report", "Cover errors too", "Files: a.py", None, "")
    assert "<implementation_plan>" not in plain
    assert "(the run changed nothing)" in plain
    assert "Cover errors too" in plain


def test_rejection_prompts_frame_the_relay_rounds() -> None:
    plan = {
        "goal": "Add a report module",
        "interfaces": [
            {
                "signature": "def describe() -> str",
                "contract": "Returns a short summary; never raises.",
                "location": "src/demo/factory_report.py",
            }
        ],
        "acceptance_criteria": ["describe() mentions OpenFactory"],
        "steps": ["Add the module", "Cover it with a test"],
        "known_bugs": ["describe() drops the task context"],
        "pseudo_code": "def describe(): return TASK",
    }

    # The drafter's round: its own section is the whole input, and the
    # plan's shape stays in the skill — the drafter owns the plan, so its
    # round never carries one.
    redraft = redraft_prompt("The plan misses the header link.")
    assert "<review_feedback>" in redraft
    assert "The plan misses the header link." in redraft
    assert "Re-draft the implementation plan" in redraft
    assert "implementation_plan" not in redraft
    assert "OPENFACTORY_RESULT" in redraft

    # The tester's round: its own section, or — when the section is the
    # explicit `none` — the re-drafted plan the tests must follow instead.
    # The barrier phrases are asserted on the whitespace-joined prompt,
    # which the template's own line wrapping never breaks.
    retest = retest_prompt("The tests must pin the summary's wording.", plan)
    assert "<review_feedback>" in retest
    assert "The tests must pin the summary's wording." in retest
    assert "<implementation_plan>" in retest
    assert "Goal: Add a report module" in retest
    assert "Only the declared test paths are in your view" in " ".join(retest.split())
    moved = retest_prompt("none", plan)
    assert "<review_feedback>" not in moved
    assert "Nothing is addressed to you" in moved
    assert "the drafter re-planned upstream" in moved
    assert "<implementation_plan>" in moved
    assert "Goal: Add a report module" in moved
    # The plan block dedents with the template in both branches.
    assert "        <implementation_plan>" not in moved
    assert "        <implementation_plan>" not in retest

    # The implementer's round: its own section or the `none`, the plan
    # either way, and the information barrier unchanged.
    recode = recode_prompt("Cover the report module's error behavior.", plan)
    assert "<review_feedback>" in recode
    assert "Cover the report module's error behavior." in recode
    assert "<implementation_plan>" in recode
    assert "every declared test path is outside your view" in recode
    upstream = recode_prompt("none", plan)
    assert "<review_feedback>" not in upstream
    assert "Nothing is addressed to you" in upstream
    assert "the relay upstream of you changed" in upstream
    assert "<implementation_plan>" in upstream
    assert "Goal: Add a report module" in upstream
    assert "every declared test path is outside your view" in " ".join(upstream.split())
    assert "        <implementation_plan>" not in upstream


def test_conflict_prompt_carries_the_resolution_contract() -> None:
    report = ConflictReport(
        base_branch="main",
        base_sha="abc123def456",
        head_sha="fed654",
        conflicts=["app.py", "lib/util.py"],
        output="the rebase onto origin/main stopped with conflicts",
    )
    prompt = " ".join(conflict_prompt(report).split())
    # The base/ref diagnostics and every conflicted path are in the prompt.
    assert "<rebase_conflict>" in prompt
    assert "Base branch: main" in prompt
    assert "abc123def456" in prompt
    assert "fed654" in prompt
    assert "app.py" in prompt
    assert "lib/util.py" in prompt
    assert "the rebase onto origin/main stopped with conflicts" in prompt
    # The round's own task and outcome; the resolution policy lives in the skill.
    assert "Resolve every reported conflict" in prompt
    assert "autonomously" in prompt
    assert "OPENFACTORY_RESULT" in prompt
    assert '"done"' in prompt


def test_conflict_prompt_falls_back_gracefully_on_missing_fields() -> None:
    prompt = " ".join(conflict_prompt(ConflictReport()).split())
    assert "Base branch: the configured base branch" in prompt
    assert "unknown" in prompt
    assert "- (none reported)" in prompt
    assert "The rebase reported no further diagnostics." in prompt


def test_default_skill_sets_the_factory_policy() -> None:
    assert "OpenFactory" in DEFAULT_IMPLEMENTER_SKILL
    # The description is minimal and instructs minimal, professional output.
    assert "keep responses minimal and professional" in DEFAULT_IMPLEMENTER_SKILL
    # The core rule: checks belong to the automation, not the agent.
    assert "Do **not** run static checks" in DEFAULT_IMPLEMENTER_SKILL
    assert "<check_report>" in DEFAULT_IMPLEMENTER_SKILL
    assert "pytest" in DEFAULT_IMPLEMENTER_SKILL
    # The skill also sets the communication standard.
    assert "Write professionally and concisely" in DEFAULT_IMPLEMENTER_SKILL


def test_default_skill_sets_the_conflict_resolution_policy() -> None:
    skill = " ".join(DEFAULT_IMPLEMENTER_SKILL.split())
    # The rebase-conflict round is a first-class input with its own rules:
    # resolve everything, preserve both intents, never touch Git or the human.
    assert "<rebase_conflict>" in skill
    assert "Resolve every reported conflict" in skill
    assert "preserving the original task's intent and the upstream intent" in skill
    assert "Never run Git in any form" in skill
    assert "git rebase --continue" in skill
    assert "never run checks" in skill
    assert "never ask the human a question" in skill


def test_default_skill_sets_the_information_barrier() -> None:
    """The implementer's contract: the tests are the tester's.

    The skill never names a concrete test path — it cannot, one run's
    globs are not another's — but the boundary itself is stated once as
    a first-class section and echoed wherever a round could forget it:
    the plan rounds, the check reports, the result protocol.
    """
    skill = " ".join(DEFAULT_IMPLEMENTER_SKILL.split())
    assert "The tests are the tester's" in skill
    assert "outside your view" in skill
    assert "never name a test path in your output" in skill
    # The check-report round arrives pre-filtered, and the skill says so.
    assert "reduced to your view" in skill
    assert "Test paths, test names, and raw tool output never appear" in skill
    assert "re-verify your change against the plan instead of guessing" in skill
    # The result protocol keeps the same boundary.
    assert "every one of them is inside your view" in skill
    # And the old "with tests" framing is gone: the implementer does not
    # write tests at all.
    assert "changes with tests" not in skill


def test_default_skill_is_self_contained() -> None:
    """The skill carries everything the agent needs — including the exact
    result-protocol shapes — and never defers to another document."""
    for skill in (DEFAULT_IMPLEMENTER_SKILL, DEFAULT_PLANNER_SKILL):
        assert "OPENFACTORY_RESULT:" in skill
        assert "see the" not in skill
        assert "agent definition" not in skill
    assert '"status":"done"' in DEFAULT_IMPLEMENTER_SKILL
    assert '"changed_files"' in DEFAULT_IMPLEMENTER_SKILL
    assert '"status":"question"' in DEFAULT_IMPLEMENTER_SKILL


def test_planner_skill_sets_the_planning_policy() -> None:
    assert "planner" in DEFAULT_PLANNER_SKILL.lower()
    # The interview asks one focused question and stops when nothing
    # material is missing.
    assert "one focused question" in DEFAULT_PLANNER_SKILL
    assert "never modify, commit, or push" in DEFAULT_PLANNER_SKILL
    # The plan balances item count against item complexity: few simple items.
    skill = " ".join(DEFAULT_PLANNER_SKILL.split())
    assert "few simple items" in skill
    # The result protocol carries the structured plan.
    assert '"goal_title"' in skill
    assert '"plan"' in skill
    assert '"items"' in skill
    assert '"contribution"' in skill
    # And it explains how the fields become the filed issues.
    assert "tracker label" in skill
    assert "in-scope section" in skill


def test_agent_skill_is_an_immutable_builtin() -> None:
    """Every factory agent's skill is a built-in constant, resolved by name.

    There is no operator-writable artifact behind it: the settings page, the
    bundle writer, and every run share this one source unchanged.
    """
    for name, skill in FACTORY_AGENT_SKILLS.items():
        assert agent_skill(name) == skill
    # Unknown agents are rejected loudly, never silently defaulted.
    with pytest.raises(ValueError, match="unknown factory agent"):
        agent_skill("builder")


def test_every_factory_agent_has_a_self_contained_skill() -> None:
    """Each skill carries its role's whole contract — boundaries, the
    one-question-per-round policy, and the exact result-protocol shapes —
    and never defers to another document or a no-op judgment of itself."""
    skills = {
        "implementer": DEFAULT_IMPLEMENTER_SKILL,
        "drafter": DEFAULT_DRAFTER_SKILL,
        "tester": DEFAULT_TESTER_SKILL,
        "reviewer": DEFAULT_REVIEWER_SKILL,
        "planner": DEFAULT_PLANNER_SKILL,
    }
    # Each skill names the role it binds its reader to.
    role_names = {
        "implementer": "coding agent",
        "drafter": "drafter",
        "tester": "tester",
        "reviewer": "reviewer",
        "planner": "planner",
    }
    for name, skill in skills.items():
        assert role_names[name] in skill.lower()
        assert "OPENFACTORY_RESULT:" in skill
        assert "see the" not in skill
        assert "agent definition" not in skill
        # No skill asks whether to no-op, and none carries a self-judgment
        # field: skipping decisions belong to the relay, not the agent.
        assert "no-op" not in skill.lower()
        assert "noop" not in skill.lower()


def test_the_relay_skills_set_their_role_contracts() -> None:
    drafter = " ".join(DEFAULT_DRAFTER_SKILL.split())
    tester = " ".join(DEFAULT_TESTER_SKILL.split())
    reviewer = " ".join(DEFAULT_REVIEWER_SKILL.split())

    # The drafter plans: structured, falsifiable, never a file it writes.
    assert "never write code, tests, or any file" in drafter
    assert "one question per round" in drafter
    assert "never delivered to another agent as a fresh prompt" in drafter
    assert '"implementation_plan"' in drafter
    assert '"acceptance_criteria"' in drafter
    assert '"known_bugs"' in drafter
    assert '"pseudo_code"' in drafter
    assert "guidance only" in drafter

    # The tester writes only declared test paths, aiming to falsify.
    assert "only at the run's declared test paths" in tester
    assert "workspace_bulk_fs" in tester
    assert "limited to the declared test paths" in tester
    assert "would falsify" in tester
    assert "one question per round" in tester
    assert '"changed_files"' in tester

    # The reviewer: the prompt is authoritative, the plan context only, and
    # the verdict is binary.
    assert "authoritative" in reviewer
    assert "context only" in reviewer
    assert "may — and should — reject" in reviewer
    assert "Never accept workarounds or deferred work" in reviewer
    assert "one question per round" in reviewer
    assert "not a verdict" in reviewer
    assert '"approved"' in reviewer
    assert '"drafter"' in reviewer
    assert '"tester"' in reviewer
    assert '"implementer"' in reviewer
    assert "never reject without naming what must change" in reviewer


def test_write_bundle_injects_the_builtin_skill_not_an_operator_file(
    tmp_path: Path,
) -> None:
    """No operator-writable artifact exists behind a skill: even a file
    planted where the old override machinery looked never changes what a
    run sees — the bundle always carries the factory's built-in skill."""
    settings = Settings(_env_file=None, state_dir=tmp_path / "state")
    planted = tmp_path / "state" / "skills" / "implementer" / "SKILL.md"
    planted.parent.mkdir(parents=True)
    planted.write_text("# Operator skill\n\nNever run tests yourself.\n", encoding="utf-8")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings)

    injected = (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert injected == DEFAULT_IMPLEMENTER_SKILL
    # The workspace instructions route to the skill — the one contract.
    agents_md = (workspace / "AGENTS.md").read_text(encoding="utf-8")
    assert ".opencode/skills/openfactory/SKILL.md" in agents_md
    assert "OPENFACTORY_RESULT:" in agents_md
    implementer_md = (workspace / ".opencode" / "agents" / "factory-implementer.md").read_text(
        encoding="utf-8"
    )
    assert ".opencode/skills/openfactory/SKILL.md" in implementer_md


def test_the_bundle_has_one_source_per_fact(tmp_path: Path) -> None:
    """Policies and protocol shapes live in the skill alone; the agent
    definition and the workspace instructions only name the role and route to
    it, so the agent never meets the same information twice."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings)

    definition = " ".join(
        (workspace / ".opencode" / "agents" / "factory-implementer.md")
        .read_text(encoding="utf-8")
        .split()
    )
    agents_md = " ".join((workspace / "AGENTS.md").read_text(encoding="utf-8").split())
    skill = " ".join(
        (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md")
        .read_text(encoding="utf-8")
        .split()
    )

    # Both always-visible files route to the one contract.
    assert ".opencode/skills/openfactory/SKILL.md" in definition
    assert ".opencode/skills/openfactory/SKILL.md" in agents_md
    # And neither restates the skill's policies or its protocol shapes.
    for general in (definition, agents_md):
        assert "static checks" not in general
        assert "rebase" not in general.lower()
        assert '"status"' not in general
    # The skill carries them all — the conflict round's autonomy included.
    assert "Resolve every reported conflict" in skill
    assert "Never run Git in any form" in skill
    assert '"status":"done"' in skill


def test_write_bundle_binds_the_switched_model(tmp_path: Path) -> None:

    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    write_bundle(workspace, settings)
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert models["coder"]["modelID"] == "coder"

    write_bundle(workspace, settings, model_bindings={"coder": "switch/kimi-k3"})
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    # The OpenCode alias stays `factory/coder`; only its binding moves to the
    # gateway's switch namespace.
    assert coder["modelID"] == "switch/kimi-k3"
    assert config["model"] == settings.coder_model


def test_write_bundle_binds_only_the_switched_agents_alias(tmp_path: Path) -> None:
    """A per-agent switch rewrites exactly one binding: every other agent's
    entry keeps the stable alias, so a switch never reshapes the picker."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    write_bundle(
        workspace,
        settings,
        model_bindings={"drafter": "switch/kimi-k3"},
        agent="drafter",
    )
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert models["drafter"]["modelID"] == "switch/kimi-k3"
    for alias in ("coder", "planner", "tester", "reviewer"):
        assert models[alias]["modelID"] == alias
        assert models[alias]["name"] == f"Factory {alias.title()}"


def test_write_bundle_lists_every_agent_in_the_picker(tmp_path: Path) -> None:
    """The provider's model picker carries one entry per factory agent,
    labeled and bound to the stable alias by default."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings)

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert set(models) == {"coder", "planner", "drafter", "tester", "reviewer"}
    assert models["coder"]["name"] == "Factory Coder"
    assert models["drafter"]["name"] == "Factory Drafter"
    assert models["tester"]["name"] == "Factory Tester"
    assert models["reviewer"]["name"] == "Factory Reviewer"


def test_write_bundle_denies_shell_and_network_tools(tmp_path: Path) -> None:
    """The agent never gets a shell or web access; the gate owns checks, the
    backend owns git, and `--auto` never overrides a configured deny."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings)

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    permissions = config["permissions"]
    denies = {
        (entry["action"], entry["resource"])
        for entry in permissions
        if entry["effect"] == "deny"
    }
    assert ("shell", "*") in denies, "the blanket shell deny must be present"
    assert ("webfetch", "*") in denies
    assert ("websearch", "*") in denies
    # Ordered rules: the broad allow stays first, denies after it win.
    assert permissions[0] == {"action": "*", "resource": "*", "effect": "allow"}


def test_write_bundle_injects_the_workspace_fs_tool(tmp_path: Path) -> None:
    """The implementer gets the bulk tool, scoped by a generated policy file.

    The tool is a factory-managed plugin in the workspace bundle — not part of
    the operator's own OpenCode config — and never adds shell or network access.
    """
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings)

    source = (workspace / ".opencode/plugins/workspace-fs/index.ts").read_text(encoding="utf-8")
    assert source == workspace_fs_plugin_source()
    assert "name: TOOL" in source
    assert "namespace: NAMESPACE" in source
    assert "workspace_bulk_fs" in source
    for operation in ("move", "copy", "delete", "rename"):
        assert f'"{operation}"' in source
    assert "**/*.*" in source

    scope = json.loads(
        (workspace / ".opencode/workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "implementer"
    assert scope["read_only"] is False
    assert scope["allow"] == ["**"]
    for protected in (".git/**", ".opencode/**", "opencode.json", "opencode.jsonc", "AGENTS.md"):
        assert protected in scope["deny"]

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert {"action": "workspace_bulk_fs", "resource": "*", "effect": "allow"} in config[
        "permissions"
    ]
    assert "mcp" not in config
    assert "plugins" not in config
    assert "workspace_bulk_fs" in DEFAULT_IMPLEMENTER_SKILL
    assert "workspace_bulk_fs" in (
        workspace / ".opencode/agents/factory-implementer.md"
    ).read_text(encoding="utf-8")


def test_workspace_fs_scope_override_cannot_unlock_protected_paths(tmp_path: Path) -> None:
    """Manifest/view code can narrow the tool, but never widen it to factory files."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(
        workspace,
        settings,
        agent="implementer",
        workspace_tool_scope={
            "role": "tester",
            "allow": ["src/backend/tests/**", ".git/**"],
            "deny": ["src/backend/**"],
        },
    )

    scope = json.loads(
        (workspace / ".opencode/workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "tester"
    assert scope["allow"] == ["src/backend/tests/**", ".git/**"]
    # The tester's source deny and all factory-protected paths survive.
    assert "src/backend/**" in scope["deny"]
    for protected in (".git/**", ".opencode/**", "opencode.json", "AGENTS.md"):
        assert protected in scope["deny"]


def test_workspace_fs_scope_keeps_an_empty_allow_empty(tmp_path: Path) -> None:
    """An empty allow list is a policy — touch nothing — not a missing one.

    Only a *missing* key means "no policy given" and widens to the full
    default. The layout manifest is protected like every factory path: a
    role that could move it could rewrite its own bounds.
    """
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(
        workspace,
        settings,
        agent="tester",
        workspace_tool_scope={"role": "tester", "allow": [], "deny": []},
    )

    scope = json.loads(
        (workspace / ".opencode/workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "tester"
    assert scope["allow"] == []
    assert "openfactory.yaml" in scope["deny"]


def test_denied_paths_become_permission_rules_without_leaking_the_bounds(
    tmp_path: Path,
) -> None:
    """The view's deny globs are the OpenCode read and edit denies.

    One declared deny glob that alternates becomes one rule per variant,
    so the deny never widens because a permission matcher did not speak
    braces — and with no deny there is no barrier, so no rule appears.
    """
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(
        workspace,
        settings,
        agent="implementer",
        workspace_tool_scope={
            "role": "implementer",
            "allow": ["**"],
            "deny": ["tests/**", "src/frontend/**/*.{test.ts,spec.tsx}"],
        },
    )

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    denies = {
        (entry["action"], entry["resource"])
        for entry in config["permissions"]
        if entry["effect"] == "deny"
    }
    for resource in (
        "tests/**",
        "src/frontend/**/*.test.ts",
        "src/frontend/**/*.spec.tsx",
    ):
        assert ("read", resource) in denies
        assert ("edit", resource) in denies
    # The bounds themselves are policy, not content.
    for resource in ("openfactory.yaml", "opencode.json", "opencode.jsonc"):
        assert ("read", resource) in denies
    assert (
        "read",
        ".opencode/workspace-fs.scope.json",
    ) in denies

    # No deny in the view: no barrier rules, and the manifest stays
    # readable — it names nothing this role must not see.
    other = tmp_path / "other"
    other.mkdir()
    write_bundle(other, settings, agent="implementer")
    bare = json.loads((other / "opencode.json").read_text(encoding="utf-8"))
    bare_denies = {
        (entry["action"], entry["resource"])
        for entry in bare["permissions"]
        if entry["effect"] == "deny"
    }
    assert all(
        ("read", resource) not in bare_denies
        for resource in ("tests/**", "openfactory.yaml")
    )


def test_workspace_fs_plugin_guards_escapes_and_applies_atomically() -> None:
    source = workspace_fs_plugin_source()
    assert "must be relative to the workspace" in source
    assert 'part === ".."' in source
    assert "escapes the workspace through a symlink" in source
    assert "Validate the entire batch before touching the workspace" in source
    assert "failed atomically" in source
    assert "destination template" in source
    # Collision, regex, and symlink failures must be explicit and actionable.
    assert "destination already exists" in source
    assert "destination is also a source" in source
    assert "invalid regex selector" in source
    assert "escapes the workspace through a symlink" in source
    # A policy refusal never names the refused path: the implementer must
    # not learn a hidden test path by probing the tool.
    assert "outside this agent's filesystem policy" in source
    assert "filesystem policy: ${rel}" not in source
    assert "filesystem policy: ${childRel}" not in source


def test_write_bundle_planner_agent(tmp_path: Path) -> None:
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings, agent="planner")

    injected = (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert injected == DEFAULT_PLANNER_SKILL
    agents_md = (workspace / "AGENTS.md").read_text(encoding="utf-8")
    assert ".opencode/skills/openfactory/SKILL.md" in agents_md
    planner_md = (workspace / ".opencode" / "agents" / "factory-planner.md").read_text(
        encoding="utf-8"
    )
    # The planner rides its own alias and defers to the skill for its
    # contract; the plan protocol lives in the skill, not the definition.
    assert f"model: {settings.planner_model}" in planner_md
    assert ".opencode/skills/openfactory/SKILL.md" in planner_md
    assert '"status"' not in planner_md
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-planner"
    assert config["providers"]["factory"]["models"]["planner"]["modelID"] == "planner"
    # The planner is read-only; the bulk mutation tool is not in its bundle.
    assert not (workspace / ".opencode/plugins/workspace-fs/index.ts").exists()
    assert not (workspace / ".opencode/workspace-fs.scope.json").exists()
    assert {"action": "workspace_bulk_fs", "resource": "*", "effect": "deny"} in config[
        "permissions"
    ]


def test_write_bundle_tester_agent(tmp_path: Path) -> None:
    """The tester writes tests, so it carries the bulk tool — scoped to its
    role — plus its own skill, while every definition still ships."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings, agent="tester")

    injected = (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert injected == DEFAULT_TESTER_SKILL
    tester_md = (workspace / ".opencode" / "agents" / "factory-tester.md").read_text(
        encoding="utf-8"
    )
    assert f"model: {settings.tester_model}" in tester_md
    assert "declared test paths" in tester_md
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-tester"
    assert config["providers"]["factory"]["models"]["tester"]["modelID"] == "tester"
    # The tester may mutate files: the tool ships, scoped by role.
    assert (workspace / ".opencode/plugins/workspace-fs/index.ts").exists()
    scope = json.loads(
        (workspace / ".opencode/workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "tester"
    assert scope["read_only"] is False
    assert {"action": "workspace_bulk_fs", "resource": "*", "effect": "allow"} in config[
        "permissions"
    ]


def test_write_bundle_read_only_relay_agents(tmp_path: Path) -> None:
    """The drafter and the reviewer read and judge; their bundles carry their
    own skills, no mutation tool, and an explicit tool deny."""
    settings = Settings(_env_file=None)
    for agent, skill, alias in (
        ("drafter", DEFAULT_DRAFTER_SKILL, settings.drafter_model),
        ("reviewer", DEFAULT_REVIEWER_SKILL, settings.reviewer_model),
    ):
        workspace = tmp_path / f"workspace-{agent}"
        workspace.mkdir()
        write_bundle(workspace, settings, agent=agent)

        injected = (
            workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md"
        ).read_text(encoding="utf-8")
        assert injected == skill
        definition = (
            workspace / ".opencode" / "agents" / f"factory-{agent}.md"
        ).read_text(encoding="utf-8")
        assert f"model: {alias}" in definition
        config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
        assert config["default_agent"] == f"factory-{agent}"
        assert config["providers"]["factory"]["models"][agent]["modelID"] == agent
        # Read-only roles: the mutation tool never ships, and its use is
        # denied even if a model tries it anyway.
        assert not (workspace / ".opencode/plugins/workspace-fs/index.ts").exists()
        assert not (workspace / ".opencode/workspace-fs.scope.json").exists()
        assert {"action": "workspace_bulk_fs", "resource": "*", "effect": "deny"} in config[
            "permissions"
        ]


def test_write_bundle_ships_every_agent_definition(tmp_path: Path) -> None:
    """Every agent's definition ships in every workspace — the send command's
    `--agent` flag selects which one runs — while the skill is the selected
    agent's alone."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    write_bundle(workspace, settings, agent="reviewer")

    agents_dir = workspace / ".opencode" / "agents"
    shipped = {path.name for path in agents_dir.iterdir()}
    assert shipped == {
        "factory-implementer.md",
        "factory-planner.md",
        "factory-drafter.md",
        "factory-tester.md",
        "factory-reviewer.md",
    }
    # Each definition rides its own alias.
    implementer_md = (agents_dir / "factory-implementer.md").read_text(encoding="utf-8")
    assert "model: factory/coder" in implementer_md
    planner_md = (agents_dir / "factory-planner.md").read_text(encoding="utf-8")
    assert "model: factory/planner" in planner_md
    drafter_md = (agents_dir / "factory-drafter.md").read_text(encoding="utf-8")
    assert "model: factory/drafter" in drafter_md
    tester_md = (agents_dir / "factory-tester.md").read_text(encoding="utf-8")
    assert "model: factory/tester" in tester_md
    reviewer_md = (agents_dir / "factory-reviewer.md").read_text(encoding="utf-8")
    assert "model: factory/reviewer" in reviewer_md
    # And the workspace carries only the selected agent's skill.
    injected = (workspace / ".opencode" / "skills" / "openfactory" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    assert injected == DEFAULT_REVIEWER_SKILL


def test_write_bundle_binds_the_planners_switched_model(tmp_path: Path) -> None:
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    write_bundle(
        workspace,
        settings,
        model_bindings={"planner": "switch/haiku-cheap"},
        agent="planner",
    )
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    # Only the planner's binding moves; the coder alias is untouched.
    assert models["planner"]["modelID"] == "switch/haiku-cheap"
    assert models["coder"]["modelID"] == "coder"


async def test_agent_send_uses_the_operators_model_choice(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Done."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"ok"}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model="kimi-k3"))
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"

    # The chosen model rides the switch namespace behind the stable alias.

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    assert coder["modelID"] == "switch/kimi-k3"
    # And the session key covers every agent's alias plus the switched model.
    assert keys.issued[0][3] == ["coder", "planner", "drafter", "tester", "reviewer", "switch/*"]


async def test_agent_send_without_an_override_keeps_the_default(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Done."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"ok"}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None))
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    coder = config["providers"]["factory"]["models"]["coder"]
    assert coder["modelID"] == "coder"


async def test_agent_send_planner_uses_the_planner_role(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Planned."}}\n'
        'OPENFACTORY_RESULT: {"status":"question","question":"Which area first?"}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None), agent="planner")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="A reporting feature",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "question"
    assert result.question == "Which area first?"

    command = sandbox.calls[0]["command"]
    assert "factory-planner" in command
    assert settings.planner_model in command
    prompt = command[-1]
    assert "Refine the following feature idea" in prompt

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-planner"


async def test_agent_send_planner_binds_the_operators_choice(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        'OPENFACTORY_RESULT: {"status":"done","goal_title":"Add a report",'
        '"plan":"1. Add it.","items":[{"title":"Add a report",'
        '"contribution":"Add factory_report.py"}]}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model="haiku-cheap"), agent="planner")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="A reporting feature",
        answer="Target the demo area",
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"
    assert result.goal_title == "Add a report"
    assert result.plan == "1. Add it."
    assert result.items == [
        {"title": "Add a report", "contribution": "Add factory_report.py"}
    ]

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert models["planner"]["modelID"] == "switch/haiku-cheap"
    assert models["coder"]["modelID"] == "coder"


async def test_agent_send_drafter_uses_the_drafter_role(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Drafted."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"Drafted the plan",'
        '"implementation_plan":{"goal":"Add a report module","interfaces":[],'
        '"acceptance_criteria":["describe() mentions OpenFactory"],'
        '"steps":["Add the module"],"known_bugs":[]}}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None), agent="drafter")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"
    assert (result.implementation_plan or {})["goal"] == "Add a report module"

    command = sandbox.calls[0]["command"]
    assert "factory-drafter" in command
    assert settings.drafter_model in command
    prompt = command[-1]
    assert "Draft the implementation plan" in prompt

    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-drafter"


async def test_agent_send_reviewer_uses_the_reviewer_role(tmp_path: Path) -> None:
    keys = _StubKeys()
    approved_stream = (
        '{"type":"text","part":{"type":"text","text":"Approved."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"Approved the change",'
        '"approved":true}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, approved_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    reviewer = OpenCodeAgent(settings, store=_StubStore(model=None), agent="reviewer")
    reviewer.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await reviewer.open("run_1", emit=_quiet)
    result = await reviewer.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        implementation_plan={
            "goal": "Add a report module",
            "interfaces": [],
            "acceptance_criteria": ["describe() mentions OpenFactory"],
            "steps": ["Add the module"],
            "known_bugs": [],
        },
        diff="diff --git a/src/demo/factory_report.py b/src/demo/factory_report.py",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    # The verdict rides the result typed: a boolean approved, no feedback.
    assert result.status == "done"
    assert result.approved is True
    assert result.feedback is None

    command = sandbox.calls[0]["command"]
    assert "factory-reviewer" in command
    assert settings.reviewer_model in command
    prompt = command[-1]
    # The judged round: the authoritative prompt, the plan as context, and
    # the diff — never a first implementation or a drafting frame.
    assert "Judge the following change production-ready." in prompt
    assert "Add a report" in prompt
    assert "Goal: Add a report module" in prompt
    assert "diff --git a/src/demo/factory_report.py" in prompt
    assert "The task is authoritative" in prompt
    assert "Implement the following engineering task" not in prompt
    assert "Draft the implementation plan" not in prompt


async def test_agent_send_rejection_sections_select_the_relay_prompts(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [_ok_result(), _ok_result(), _ok_result(), _ok_result()],
    )
    settings = _settings(tmp_path)
    plan = {
        "goal": "Add a report module",
        "interfaces": [],
        "acceptance_criteria": ["describe() mentions OpenFactory"],
        "steps": ["Add the module"],
        "known_bugs": [],
    }
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    # The rejection's relay frames the round it re-enters — each role's own
    # section, or the upstream change when the section is `none` — ahead of
    # any role prompt a first round would have used.
    drafter = OpenCodeAgent(settings, agent="drafter")
    drafter.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)
    handle = await drafter.open("run_1", emit=_quiet)
    await drafter.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        review_feedback="The plan misses the header link.",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    prompt = sandbox.calls[0]["command"][-1]
    assert "Re-draft the implementation plan" in prompt
    assert "The plan misses the header link." in prompt
    assert "Draft the implementation plan" not in prompt

    tester = OpenCodeAgent(settings, agent="tester")
    tester.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)
    handle = await tester.open("run_2", emit=_quiet)
    await tester.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        implementation_plan=plan,
        review_feedback="none",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    prompt = sandbox.calls[1]["command"][-1]
    assert "Nothing is addressed to you" in prompt
    assert "the drafter re-planned upstream" in prompt
    assert "Goal: Add a report module" in prompt
    assert "Rewrite the tests that would falsify" in prompt

    implementer = OpenCodeAgent(settings)
    implementer.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)
    handle = await implementer.open("run_3", emit=_quiet)
    await implementer.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        implementation_plan=plan,
        review_feedback="Cover the report module's error behavior.",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    prompt = sandbox.calls[2]["command"][-1]
    assert "Fix the implementation" in prompt
    assert "Cover the report module's error behavior." in prompt
    assert "Goal: Add a report module" in prompt
    # The relay round is its own frame, never a first implementation.
    assert "Implement the following engineering task" not in prompt

    # A rejection addressed to the implementer alone never re-enters the
    # drafter: a send without a section keeps each role's own round.
    await implementer.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        implementation_plan=plan,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    prompt = sandbox.calls[3]["command"][-1]
    assert "Implement the following engineering task" in prompt
    assert "The reviewer rejected the change" not in prompt


async def test_agent_send_embeds_the_drafted_plan_in_the_implementers_prompt(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    done_stream = 'OPENFACTORY_RESULT: {"status":"done","summary":"ok"}'
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None))
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        implementation_plan={
            "goal": "Add a report module",
            "interfaces": [
                {
                    "signature": "def describe() -> str",
                    "contract": "Returns a short summary; never raises.",
                    "location": "src/demo/factory_report.py",
                }
            ],
            "acceptance_criteria": ["describe() mentions OpenFactory"],
            "steps": ["Add the module"],
            "known_bugs": [],
        },
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    prompt = sandbox.calls[0]["command"][-1]
    assert "<implementation_plan>" in prompt
    assert "Goal: Add a report module" in prompt
    assert "def describe() -> str (src/demo/factory_report.py)" in prompt
    # The plan is the frame's only new content: the task keeps its own tag.
    assert "<task>" in prompt


# ── persistent-session runtime ────────────────────────────────────────────────


class _StubKeys:
    def __init__(self) -> None:
        self.issued: list[tuple[str, str, str | None, list[str] | None]] = []
        self.revoked: list[str] = []

    async def issue(
        self,
        run_id: str,
        phase: str,
        *,
        duration: str | None = None,
        models: list[str] | None = None,
    ):
        self.issued.append((run_id, phase, duration, models))
        return GatewayKey(key=f"sk-{run_id}-{len(self.issued)}", alias=f"{run_id}-{phase}")

    async def revoke(self, key: GatewayKey) -> None:
        self.revoked.append(key.key)


class _StubSandbox:
    """Stands in for DockerSandbox; scripts results per invocation."""

    def __init__(self, settings: Settings, results: list[SandboxResult]) -> None:
        self.settings = settings
        self.results = list(results)
        self.calls: list[dict] = []

    async def run(
        self,
        workspace,
        command,
        *,
        run_id,
        on_line=None,
        llm_key=None,
        labels=None,
        volumes=(),
        name=None,
        extra_env=None,
    ):
        self.calls.append(
            {
                "command": command,
                "llm_key": llm_key,
                "labels": labels,
                "volumes": volumes,
                "name": name,
                "workspace": workspace,
                "extra_env": extra_env,
            }
        )
        return self.results.pop(0)


class _StubStore:
    """Just enough store for the OpenCode agent's model lookup."""

    def __init__(self, model: str | None = None) -> None:
        self.model = model

    async def get_agent_model(self, agent: str) -> str | None:
        return self.model


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        agents_dir=tmp_path / "agents",
        workspaces_dir=tmp_path / "workspaces",
        host_agents_dir=None,
    )


def _runtime(tmp_path: Path, keys: _StubKeys, sandbox: _StubSandbox) -> AgentRuntime:
    settings = _settings(tmp_path)
    return AgentRuntime(settings, keys=keys, sandbox=sandbox)


def _ok_result() -> SandboxResult:
    return SandboxResult(0, "", "", [])


async def test_open_creates_the_instance_and_reattaches(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))

    first = await runtime.open("run_1")
    assert first.instance_id == "run_1"
    assert first.session_id.startswith("ses_")

    meta_path = runtime.instance_dir("run_1") / "meta.json"
    assert meta_path.is_file()
    assert (runtime.instance_dir("run_1") / "session").is_dir()
    # The key file is backend-private.
    assert oct(meta_path.stat().st_mode & 0o777) == "0o600"

    second = await runtime.open("run_1")
    assert second.session_id == first.session_id
    # Reattaching must not mint a second key.
    assert len(keys.issued) == 1
    assert keys.issued[0][2] == "24h"  # the per-instance TTL
    # Session keys cover every agent's alias and the runtime-switch namespace.
    assert keys.issued[0][3] == ["coder", "planner", "drafter", "tester", "reviewer", "switch/*"]


async def test_send_mounts_the_session_and_labels_the_container(tmp_path: Path) -> None:
    keys = _StubKeys()
    sandbox = _StubSandbox(_settings(tmp_path), [_ok_result()])
    runtime = _runtime(tmp_path, keys, sandbox)
    handle = await runtime.open("run_1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outcome = await runtime.send(
        handle, ["opencode", "run", "--session", handle.session_id], workspace
    )

    assert outcome.returncode == 0
    assert outcome.rate_limited is False
    call = sandbox.calls[0]
    assert call["llm_key"] == "sk-run_1-1"
    assert call["labels"] == {
        # The run label stays the run id: cancel sweeps key on it alone.
        "openfactory.run": "run_1",
        "openfactory.instance": "run_1",
        "openfactory.role": "agent",
        "openfactory.agent": "implementer",
    }
    assert call["volumes"] == [(str(runtime.session_dir("run_1").resolve()), SESSION_MOUNT)]
    # OpenCode finds its session store through XDG_DATA_HOME; the mount is at
    # a top-level path so ~/.local stays creatable by the sandbox user.
    assert call["extra_env"] == {"XDG_DATA_HOME": SESSION_MOUNT}
    assert call["name"].startswith("openfactory-job-run_1-implementer-s1")


async def test_send_remints_an_expiring_key(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))
    handle = await runtime.open("run_1")

    # Simulate a run paused on a human interrupt past the key's TTL.
    meta_path = runtime.instance_dir("run_1") / "meta.json"
    payload = json.loads(meta_path.read_text(encoding="utf-8"))
    payload["key_expires_at"] = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    meta_path.write_text(json.dumps(payload), encoding="utf-8")

    sandbox = _StubSandbox(_settings(tmp_path), [_ok_result()])
    runtime.sandbox = sandbox
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    await runtime.send(handle, ["true"], workspace)

    assert len(keys.issued) == 2
    assert sandbox.calls[0]["llm_key"] == "sk-run_1-2"


async def test_send_retries_once_on_an_auth_failure(tmp_path: Path) -> None:
    keys = _StubKeys()
    auth_error = SandboxResult(
        1,
        '{"type":"error","error":{"message":"litellm.AuthenticationError: Invalid credential"}}',
        "",
        [],
    )
    sandbox = _StubSandbox(_settings(tmp_path), [auth_error, _ok_result()])
    runtime = _runtime(tmp_path, keys, sandbox)
    handle = await runtime.open("run_1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outcome = await runtime.send(handle, ["true"], workspace)

    assert outcome.returncode == 0
    assert len(sandbox.calls) == 2
    assert len(keys.issued) == 2
    # The retried send carries the freshly minted key.
    assert sandbox.calls[1]["llm_key"] == "sk-run_1-2"


async def test_send_classifies_rate_limits(tmp_path: Path) -> None:
    keys = _StubKeys()
    rate_limited = SandboxResult(
        1,
        '{"type":"error","error":{"message":"litellm.RateLimitError: 429 rate limit exceeded"}}',
        "",
        [],
    )
    sandbox = _StubSandbox(_settings(tmp_path), [rate_limited])
    runtime = _runtime(tmp_path, keys, sandbox)
    handle = await runtime.open("run_1")

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outcome = await runtime.send(handle, ["true"], workspace)

    assert outcome.rate_limited is True
    assert looks_rate_limited("Error 429: Rate limit reached")
    assert looks_rate_limited("quota exceeded for this key")
    assert not looks_rate_limited("SyntaxError: invalid syntax")
    assert looks_like_auth_failure("401 Unauthorized: invalid credential")
    assert not looks_like_auth_failure("429 rate limit (not an auth problem)")


async def test_send_without_an_instance_fails_clearly(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))

    with pytest.raises(Exception, match="missing"):
        await runtime.send(
            AgentHandle(instance_id="run_gone", session_id="ses_x"),
            ["true"],
            tmp_path,
        )


async def test_close_revokes_the_key_and_deletes_the_instance(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))
    handle = await runtime.open("run_1")

    await runtime.close(handle)

    assert keys.revoked == ["sk-run_1-1"]
    assert not runtime.instance_dir("run_1").exists()
    # The run directory went with its last agent instance.
    assert not (_settings(tmp_path).agents_dir / "run_1").exists()
    # Closing is idempotent.
    await runtime.close(handle)
    assert keys.revoked == ["sk-run_1-1"]


async def test_reconcile_closes_orphans_but_keeps_resumable_sessions(
    tmp_path: Path,
) -> None:
    from openfactory.agents.runtime import reconcile_instances
    from openfactory.models import RunCreate, RunStatus
    from openfactory.store import Store

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        agents_dir=tmp_path / "agents",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    done = await store.create_run(RunCreate(task="finished"))
    paused = await store.create_run(RunCreate(task="paused"))
    await store.finish_run(done.id, RunStatus.SUCCEEDED)
    await store.update_run(paused.id, status=RunStatus.NEEDS_INPUT)

    runtime = AgentRuntime(settings)
    for run_id in (done.id, paused.id):
        await runtime.open(run_id)
    # A garbage directory with no run and no meta is an orphan too.
    garbage = settings.agents_dir / "run_nobody"
    (garbage / "session").mkdir(parents=True)

    closed = await reconcile_instances(settings, store)

    # Per-agent instances close under their agent's name; the garbage
    # directory (a session store, no meta) closes as the flat shape.
    assert closed == [f"{done.id}/implementer", "run_nobody"]
    assert not runtime.instance_dir(done.id).exists()
    # Sessions of runs that can still resume are kept on disk.
    assert runtime.instance_dir(paused.id).is_dir()


async def test_one_session_per_agent_of_a_run(tmp_path: Path) -> None:
    """A run keeps one instance per agent: separate sessions, keys, state.

    No role ever continues another role's conversation — each agent's
    session lives under the run's directory for that agent alone, and the
    gateway key names the agent it was minted for.
    """
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))

    implementer = await runtime.open("run_1")
    tester = await runtime.open("run_1", agent="tester")

    assert implementer.agent == "implementer"
    assert tester.agent == "tester"
    assert implementer.session_id != tester.session_id
    assert runtime.instance_dir("run_1", "implementer") != runtime.instance_dir(
        "run_1", "tester"
    )
    assert (runtime.instance_dir("run_1", "implementer") / "meta.json").is_file()
    assert (runtime.instance_dir("run_1", "tester") / "meta.json").is_file()
    # Per-agent keys: each session rides its own gateway phase.
    assert keys.issued[0][1] == "session"
    assert keys.issued[1][1] == "session-tester"

    # Reattach is per agent too: each role gets its own session back.
    assert (await runtime.open("run_1")).session_id == implementer.session_id
    assert (await runtime.open("run_1", agent="tester")).session_id == tester.session_id

    # Closing one agent's session leaves the other's untouched.
    await runtime.close(implementer)
    assert not runtime.instance_dir("run_1", "implementer").exists()
    assert runtime.instance_dir("run_1", "tester").is_dir()
    assert keys.revoked == ["sk-run_1-1"]


async def test_close_run_sweeps_every_agent_of_the_run(tmp_path: Path) -> None:
    keys = _StubKeys()
    runtime = _runtime(tmp_path, keys, _StubSandbox(_settings(tmp_path), []))
    await runtime.open("run_1")
    await runtime.open("run_1", agent="tester")
    # A pre-agent-layout flat instance rides under the same run.
    legacy = runtime.settings.agents_dir / "run_1"
    legacy_meta = legacy / "meta.json"
    legacy_meta.write_text(
        json.dumps(
            {
                "run_id": "run_1",
                "session_id": "ses_flat",
                "created_at": datetime.now(UTC).isoformat(),
                "key": "sk_flat",
                "key_alias": "openfactory-run_1-flat",
                "key_virtual": False,
                "key_expires_at": None,
                "sends": 0,
            }
        ),
        encoding="utf-8",
    )

    await runtime.close_run("run_1")

    # Every agent's key is revoked and the whole run directory is gone.
    assert keys.revoked == ["sk-run_1-1", "sk-run_1-2"]
    assert not legacy.exists()
    # Idempotent: a run with nothing on disk closes as a no-op.
    await runtime.close_run("run_1")
    assert keys.revoked == ["sk-run_1-1", "sk-run_1-2"]


async def test_a_clarify_answer_continues_the_same_session(tmp_path: Path) -> None:
    """The clarify round-trip: question, pause, answer — one session.

    The human's answer goes back into the session that asked the question,
    through the same mounted session store and the same key.
    """
    keys = _StubKeys()
    sandbox = _StubSandbox(_settings(tmp_path), [_ok_result(), _ok_result()])
    runtime = _runtime(tmp_path, keys, sandbox)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    first = await runtime.open("run_1")
    await runtime.send(first, ["true"], workspace)
    # The run paused on the question; answering reattaches the session.
    resumed = await runtime.open("run_1")
    assert resumed.instance_id == first.instance_id
    assert resumed.agent == first.agent
    assert resumed.session_id == first.session_id
    await runtime.send(resumed, ["true"], workspace)

    # One session, one key, two sends — the answer reached the conversation
    # that asked the question, not a fresh one.
    assert len(keys.issued) == 1
    assert sandbox.calls[0]["volumes"] == sandbox.calls[1]["volumes"]
    assert sandbox.calls[0]["name"] != sandbox.calls[1]["name"]


async def test_reconcile_closes_every_agent_and_legacy_flat_instances(
    tmp_path: Path,
) -> None:
    """The startup reconciler walks every agent instance of every run.

    A run with two orphaned agents closes both; a pre-agent-layout flat
    instance closes as one unit; resumable runs keep every agent's
    session; a bare session store with no meta closes too.
    """
    from openfactory.agents.runtime import reconcile_instances
    from openfactory.models import RunCreate, RunStatus
    from openfactory.store import Store

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        agents_dir=tmp_path / "agents",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    done = await store.create_run(RunCreate(task="finished twice over"))
    also_done = await store.create_run(RunCreate(task="flat and finished"))
    paused = await store.create_run(RunCreate(task="paused"))
    for run in (done, also_done):
        await store.finish_run(run.id, RunStatus.SUCCEEDED)
    await store.update_run(paused.id, status=RunStatus.NEEDS_INPUT)

    runtime = AgentRuntime(settings)
    for agent in ("implementer", "tester"):
        await runtime.open(done.id, agent=agent)
        await runtime.open(paused.id, agent=agent)
    # A pre-agent-layout instance: one flat meta.json for the whole run.
    legacy = settings.agents_dir / also_done.id
    legacy.mkdir(parents=True)
    (legacy / "meta.json").write_text(
        json.dumps(
            {
                "run_id": also_done.id,
                "session_id": "ses_flat_legacy",
                "created_at": datetime.now(UTC).isoformat(),
                "key": "sk_legacy",
                "key_alias": "openfactory-flat-legacy",
                "key_virtual": False,
                "key_expires_at": None,
                "sends": 1,
            }
        ),
        encoding="utf-8",
    )
    # A garbage directory with no run and no meta is an orphan too.
    (settings.agents_dir / "run_nobody" / "session").mkdir(parents=True)

    closed = await reconcile_instances(settings, store)

    assert set(closed) == {
        f"{done.id}/implementer",
        f"{done.id}/tester",
        also_done.id,
        "run_nobody",
    }
    assert not (settings.agents_dir / done.id).exists()
    assert not legacy.exists()
    assert not (settings.agents_dir / "run_nobody").exists()
    # Every agent of a resumable run keeps its session on disk.
    assert runtime.instance_dir(paused.id, "implementer").is_dir()
    assert runtime.instance_dir(paused.id, "tester").is_dir()


async def test_agent_send_continues_the_session_and_parses_the_result(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Fixed it."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"fixed","changed_files":["a.py"]}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings)
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report='Check "lint" failed:\nE501',
        workspace=workspace,
        repo_context="Files:",
        emit=_quiet,
        run_id="run_1",
    )

    assert result.status == "done"
    assert result.summary == "fixed"
    assert result.changed_files == ["a.py"]
    command = sandbox.calls[0]["command"]
    assert "--session" in command
    assert handle.session_id in command
    # The fix prompt is what continues the session.
    assert "E501" in command[-1]

    # A rate-limited send maps to the structured status.
    sandbox.results.append(
        SandboxResult(
            1,
            '{"type":"error","error":{"message":"429 rate limit"}}',
            "",
            [],
        )
    )
    limited = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert limited.status == "rate_limited"


async def test_agent_send_scopes_the_bulk_tool_to_the_declared_view(
    tmp_path: Path,
) -> None:
    """The bulk tool's bounds come from the workspace's layout manifest.

    The tester's tool selects only the declared test globs; the
    implementer's selectors meet the information barrier — the full
    allow minus every declared test path — and the same globs deny
    read and edit in the OpenCode permissions, so no tool the agent
    brings can reach what the view hides. A manifest broken mid-run
    fails closed — the tester may touch nothing rather than everything.
    """
    keys = _StubKeys()
    sandbox = _StubSandbox(
        _settings(tmp_path), [_ok_result(), _ok_result(), _ok_result()]
    )
    workspace = tmp_path / "workspace"
    (workspace / "tests").mkdir(parents=True)
    (workspace / "openfactory.yaml").write_text(
        "apiVersion: openfactory/v1\n"
        "apps:\n"
        "  demo:\n"
        "    path: src/demo\n"
        "    tests:\n"
        "      - tests/**\n",
        encoding="utf-8",
    )

    tester = OpenCodeAgent(_settings(tmp_path), agent="tester")
    tester.runtime = AgentRuntime(_settings(tmp_path), keys=keys, sandbox=sandbox)
    handle = await tester.open("run_1", emit=_quiet)
    await tester.send(
        handle,
        task="Cover the report module",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
        run_id="run_1",
    )

    scope = json.loads(
        (workspace / ".opencode" / "workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "tester"
    assert scope["read_only"] is False
    assert scope["allow"] == ["tests/**"]
    # The factory's own paths stay denied — the manifest included, since a
    # role that could move it could rewrite its own bounds.
    assert "openfactory.yaml" in scope["deny"]
    for protected in (".git/**", ".opencode/**", "AGENTS.md"):
        assert protected in scope["deny"]

    # The implementer's view is the full allow minus every declared test
    # path: the bulk selectors meet the same barrier the read and edit
    # permissions enforce.
    implementer = OpenCodeAgent(_settings(tmp_path))
    implementer.runtime = AgentRuntime(_settings(tmp_path), keys=keys, sandbox=sandbox)
    handle = await implementer.open("run_2", emit=_quiet)
    await implementer.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
        run_id="run_2",
    )
    scope = json.loads(
        (workspace / ".opencode" / "workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "implementer"
    assert scope["allow"] == ["**"]
    # The declared test path leads the deny list; the factory's own
    # protected paths are merged in behind it, exactly as for the tester.
    assert scope["deny"][0] == "tests/**"
    for protected in (".git/**", ".opencode/**", "AGENTS.md", "openfactory.yaml"):
        assert protected in scope["deny"]
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    assert {"action": "read", "resource": "tests/**", "effect": "deny"} in config[
        "permissions"
    ]
    assert {"action": "edit", "resource": "tests/**", "effect": "deny"} in config[
        "permissions"
    ]
    # The files that carry the bounds are unreadable too: the manifest
    # names them, the scope file repeats them, the config holds them.
    assert {"action": "read", "resource": "openfactory.yaml", "effect": "deny"} in (
        config["permissions"]
    )
    assert {
        "action": "read",
        "resource": ".opencode/workspace-fs.scope.json",
        "effect": "deny",
    } in config["permissions"]
    assert {"action": "read", "resource": "opencode.json", "effect": "deny"} in config[
        "permissions"
    ]

    # A manifest the run itself broke: the tester's tool fails closed,
    # granting nothing instead of defaulting to everything.
    (workspace / "openfactory.yaml").write_text("apps: [\n", encoding="utf-8")
    handle = await tester.open("run_3", emit=_quiet)
    await tester.send(
        handle,
        task="Cover the report module",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
        run_id="run_3",
    )
    scope = json.loads(
        (workspace / ".opencode" / "workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["allow"] == []


async def test_agent_send_conflict_report_selects_the_conflict_prompt(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Resolved."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"resolved",'
        '"changed_files":["app.py"]}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings)
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    report = ConflictReport(
        base_branch="main",
        base_sha="abc123def456",
        head_sha="fed654",
        conflicts=["app.py", "lib/util.py"],
        output="the rebase onto origin/main stopped with conflicts",
    )
    # A check report and a task are present too; the conflict input is the
    # more specific one, so the conflict round — not a fix, not a first
    # implementation — is what continues the session.
    result = await agent.send(
        handle,
        task="Add a report",
        answer="Yes please",
        check_report='Check "lint" failed:\nE501',
        conflict_report=report,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    assert result.status == "done"
    assert result.summary == "resolved"
    assert result.changed_files == ["app.py"]
    command = sandbox.calls[0]["command"]
    prompt = command[-1]
    assert "<rebase_conflict>" in prompt
    assert "app.py" in prompt
    assert "lib/util.py" in prompt
    assert "abc123def456" in prompt
    assert "static checks below failed" not in prompt
    assert "Implement the following engineering task" not in prompt


async def test_agent_send_conflict_round_reuses_the_session_handle(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    implemented = 'OPENFACTORY_RESULT: {"status":"done","summary":"implemented"}'
    resolved = (
        'OPENFACTORY_RESULT: {"status":"done","summary":"resolved","changed_files":["app.py"]}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [
            SandboxResult(0, implemented + "\n", "", []),
            SandboxResult(0, resolved + "\n", "", []),
        ],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings)
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = await agent.open("run_1", emit=_quiet)
    await agent.send(
        first,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    # The graph reattaches per code entry; the conflict round lands in the
    # same session, never a fresh one.
    second = await agent.open("run_1", emit=_quiet)
    assert second.session_id == first.session_id
    assert len(keys.issued) == 1  # reattaching never mints a second key
    await agent.send(
        second,
        task="Add a report",
        answer=None,
        check_report=None,
        conflict_report=ConflictReport(base_branch="main", conflicts=["app.py"]),
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    assert len(sandbox.calls) == 2
    sessions = [call["command"][call["command"].index("--session") + 1] for call in sandbox.calls]
    assert sessions == [first.session_id, first.session_id]
    # Both sends mount the same session directory.
    assert sandbox.calls[0]["volumes"] == sandbox.calls[1]["volumes"]
    assert sandbox.calls[0]["volumes"] == [
        (str(agent.runtime.session_dir("run_1").resolve()), SESSION_MOUNT)
    ]
    # The initial round was the implement prompt; the conflict round the new one.
    assert "Implement the following engineering task" in sandbox.calls[0]["command"][-1]
    assert "<rebase_conflict>" in sandbox.calls[1]["command"][-1]


# ── deterministic conflict paths through the fake agents ─────────────────────


async def test_fake_agent_drives_a_deterministic_conflict_round(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, testing=True)
    # ask=True on purpose: a conflict round is autonomous, so even the
    # question-asking fake must not ask one here.
    agent = FakeAgent(settings, ask=True)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    conflicted = workspace / "app.py"
    conflicted.write_text(
        "VALUE = 1\n"
        "<<<<<<< HEAD\n"
        "VALUE = 99\n"
        "=======\n"
        "VALUE = 2\n"
        ">>>>>>> origin/main\n"
        "DONE = True\n",
        encoding="utf-8",
    )
    report = ConflictReport(
        base_branch="main",
        base_sha="abc123def456",
        head_sha="fed654",
        conflicts=["app.py", "gone.py"],
        output="the rebase onto origin/main stopped with conflicts",
    )
    handle = await agent.open("run_conflict", emit=_quiet)
    result = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        conflict_report=report,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    # The round is autonomous: done, never a question.
    assert result.status == "done"
    assert result.question is None
    assert result.changed_files == ["app.py"]
    assert agent.sent_conflicts == [report]
    assert agent.opened == ["run_conflict"]
    # The conflicted file is resolved in place: markers gone, both sides kept.
    resolved_text = conflicted.read_text(encoding="utf-8")
    assert "<<<<<<<" not in resolved_text
    assert "=======" not in resolved_text
    assert ">>>>>>>" not in resolved_text
    assert "VALUE = 99" in resolved_text
    assert "VALUE = 2" in resolved_text
    assert "VALUE = 1" in resolved_text
    assert "DONE = True" in resolved_text


async def test_fake_agent_conflict_round_reuses_the_same_handle(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, testing=True)
    agent = FakeAgent(settings, ask=False)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "app.py").write_text(
        "<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> origin/main\n",
        encoding="utf-8",
    )
    handle = await agent.open("run_conflict", emit=_quiet)
    first = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    second = await agent.send(
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        conflict_report=ConflictReport(base_branch="main", conflicts=["app.py"]),
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    assert first.status == "done"
    assert second.status == "done"
    # Both rounds went through the one session this run owns.
    assert agent.opened == ["run_conflict"]
    assert agent.sent_conflicts == [None, ConflictReport(base_branch="main", conflicts=["app.py"])]
    # The conflict round did not disturb the implemented work.
    assert (workspace / "src" / "demo" / "factory_report.py").is_file()
    assert "<<<<<<<" not in (workspace / "app.py").read_text(encoding="utf-8")


async def test_fake_planner_accepts_the_conflict_contract_argument(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, testing=True)
    planner = FakePlannerAgent(settings, ask=True)
    handle = await planner.open("run_plan", emit=_quiet)
    result = await planner.send(
        handle,
        task="A reporting feature",
        answer=None,
        check_report=None,
        conflict_report=ConflictReport(base_branch="main", conflicts=["app.py"]),
        workspace=tmp_path,
        repo_context="",
        emit=_quiet,
    )

    # Rebase conflicts are an implementer input; the planner accepts the
    # contract argument and its interview continues as ever.
    assert result.status == "question"
    assert result.question


async def _quiet(*args, **kwargs) -> None:
    return None
