import json
from datetime import UTC, datetime, timedelta
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

from openfactory.agents.base import (
    AgentHandle,
    AgentRole,
    AgentSend,
    ConflictReport,
    DelegateResult,
)
from openfactory.agents.opencode import OpenCodeAgent
from openfactory.agents.runtime import (
    SESSION_MOUNT,
    AgentRuntime,
    looks_like_auth_failure,
    looks_rate_limited,
)
from openfactory.config import Settings
from openfactory.models import CommitDecision, DelegateDecision
from openfactory.opencode import dossier
from openfactory.opencode.bundle import (
    DEFAULT_IMPLEMENTER_SKILL,
    DEFAULT_ORCHESTRATOR_SKILL,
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
from openfactory.testing import FakeOrchestratorAgent, FakePlannerAgent
from openfactory.tokens import GatewayKey


async def _agent_send(agent, handle, **kwargs):
    """Build one typed `AgentSend` and deliver it to an agent runner."""
    emit = kwargs.pop("emit", _quiet)
    return await agent.send(handle, request=AgentSend(**kwargs), emit=emit)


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
    assert result.payload.summary == "from ndjson"
    assert result.payload.changed_files == ["a.py"]
    assert "step_start" not in result.text


def test_parses_sentinel() -> None:
    text = 'Some output\nOPENFACTORY_RESULT: {"status":"question","question":"Which DB?"}'
    result = parse_result(text)
    assert result.status == "question"
    assert result.question == "Which DB?"


def test_parses_the_orchestrator_delegate_decision() -> None:
    text = (
        'OPENFACTORY_RESULT: {"status":"done","summary":"Delegated the round",'
        '"delegate":{"role":"tester","brief":"Write the falsifying test."}}'
    )
    result = parse_result(text, agent=AgentRole.ORCHESTRATOR)
    assert result.status == "done"
    assert result.payload.agent == AgentRole.ORCHESTRATOR
    assert result.payload.summary == "Delegated the round"
    assert result.payload.delegate == DelegateDecision(
        role="tester", brief="Write the falsifying test."
    )


def test_parses_the_orchestrator_commit_decision() -> None:
    # The relay's completion signal carries the structured commit
    # instruction — message, version impact, and the merge request's own
    # title and description — instead of a brief.
    text = (
        'OPENFACTORY_RESULT: {"status":"done","summary":"The relay is complete",'
        '"delegate":{"role":"commit","commit":{'
        '"message":"Add the report module",'
        '"version":"minor",'
        '"mr_title":"Add the report module",'
        '"mr_description":"Implements the report module with its tests."}}}'
    )
    result = parse_result(text, agent=AgentRole.ORCHESTRATOR)
    assert result.status == "done"
    assert result.payload.delegate == DelegateDecision(
        role="commit",
        commit=CommitDecision(
            message="Add the report module",
            version="minor",
            mr_title="Add the report module",
            mr_description="Implements the report module with its tests.",
        ),
    )

    # A commit decision without its payload is unshaped: the typed done
    # payload stays incomplete, so the orchestrator never commits without
    # content and instead corrects or escalates.
    blank = parse_result(
        'OPENFACTORY_RESULT: {"status":"done","delegate":{"role":"commit"}}',
        agent=AgentRole.ORCHESTRATOR,
    )
    assert blank.status == "done"
    assert blank.payload.delegate is None
    assert not blank.payload.completed()


def test_structural_repair_completes_a_truncated_commit_decision() -> None:
    """A dropped closing brace never degrades a real commit decision to prose.

    This is the exact shape of the production orchestrator line that failed a
    run: a prose summary, then a complete deeply nested commit object that
    closed the commit and delegate objects but omitted the root's `}`. Only
    the missing delimiter is completed; no field or value is invented.
    """
    line = (
        'OPENFACTORY_RESULT: {"status":"done",'
        '"summary":"Route the completed implementation to commit as a minor change.",'
        '"delegate":{"role":"commit","commit":{'
        '"message":"Add the position-configurable quality gate",'
        '"version":"minor",'
        '"mr_title":"Add the quality gate between commit and review",'
        '"mr_description":"Adds an optional third QA gate (`sonar`) that runs '
        'sonar-scanner in the existing gate sandbox before the reviewer."}}'
    )
    result = parse_result("Summary of the round.\n" + line, agent=AgentRole.ORCHESTRATOR)
    assert result.status == "done"
    assert result.payload.delegate == DelegateDecision(
        role="commit",
        commit=CommitDecision(
            message="Add the position-configurable quality gate",
            version="minor",
            mr_title="Add the quality gate between commit and review",
            mr_description=(
                "Adds an optional third QA gate (`sonar`) that runs "
                "sonar-scanner in the existing gate sandbox before the reviewer."
            ),
        ),
    )

    # Repair only closes containers: a decision missing a required field is
    # still incomplete and can never be acted on.
    truncated = parse_result(
        'OPENFACTORY_RESULT: {"status":"done","delegate":{"role":"commit","commit":{'
        '"message":"Add the gate","version":"minor","mr_title":"Add the gate"}}',
        agent=AgentRole.ORCHESTRATOR,
    )
    assert truncated.status == "done"
    assert truncated.payload.delegate is None
    assert not truncated.payload.completed()


def test_an_unshaped_delegate_decision_degrades_to_none() -> None:
    # A non-object delegate field leaves the typed done payload incomplete;
    # the orchestrator never routes without content — the round is corrected
    # once in-session and escalates to the human if still unusable.
    result = parse_result(
        'OPENFACTORY_RESULT: {"status":"done","delegate":"tester"}',
        agent=AgentRole.ORCHESTRATOR,
    )
    assert result.status == "done"
    assert result.payload.delegate is None
    assert not result.payload.completed()


def test_parses_fenced_json_fallback() -> None:
    text = 'Done.\n```json\n{"status":"done","summary":"ok","changed_files":["a.py"]}\n```'
    result = parse_result(text)
    assert result.status == "done"
    assert result.payload.summary == "ok"
    assert result.payload.changed_files == ["a.py"]


def test_parses_the_planner_plan() -> None:
    # The planner's result carries the structured plan; the whole proposal
    # validates at once, so a malformed item cannot silently drop a step.
    text = (
        'Plan ready.\nOPENFACTORY_RESULT: {"status":"done",'
        '"goal_title":"Add reporting","plan":"1. Add the module.",'
        '"items":[{"title":"Add a report","contribution":"Add factory_report.py"}]}'
    )
    result = parse_result(text, agent=AgentRole.PLANNER)
    assert result.status == "done"
    proposal = result.payload.proposal
    assert proposal is not None
    assert proposal.goal_title == "Add reporting"
    assert proposal.plan == "1. Add the module."
    assert [item.model_dump() for item in proposal.items] == [
        {"title": "Add a report", "contribution": "Add factory_report.py"}
    ]

    malformed = parse_result(
        text.replace(
            '"items":[{"title":"Add a report","contribution":"Add factory_report.py"}]',
            '"items":[{"title":"Add a report","contribution":"Add factory_report.py"},'
            '"junk","not-a-dict"]',
        ),
        agent=AgentRole.PLANNER,
    )
    assert malformed.status == "done"
    assert malformed.payload.proposal is None
    assert not malformed.payload.completed()


def test_a_failing_status_without_a_message_still_parses() -> None:
    # The typed result refuses error/rate_limited without a message; the
    # parser synthesizes one instead of crashing on the malformed line.
    errored = parse_result('OPENFACTORY_RESULT: {"status":"error"}')
    assert errored.status == "error"
    assert errored.error == "the agent reported status=error without a message"
    limited = parse_result(
        'OPENFACTORY_RESULT: {"status":"rate_limited"}', agent=AgentRole.REVIEWER
    )
    assert limited.status == "rate_limited"
    assert limited.error == "the agent reported status=rate_limited without a message"


def test_an_unknown_status_reads_as_done_and_fails_validation_downstream() -> None:
    # A status outside the closed set cannot exist on a typed result; it
    # parses as done, whose incomplete payload is then corrected once
    # in-session and escalates to the human at the consuming node if still
    # unusable.
    weird = parse_result('OPENFACTORY_RESULT: {"status":"banana"}', agent=AgentRole.ORCHESTRATOR)
    assert weird.status == "done"
    assert not weird.payload.completed()


def test_degrades_to_prose() -> None:
    done = parse_result("Implemented it.")
    assert done.status == "done"
    assert done.payload.summary == "Implemented it."


def _effect(permissions: list[dict], action: str, resource: str = "src/app.py") -> str:
    """What the ordered rules decide for one call: the last match wins."""
    return [
        rule["effect"]
        for rule in permissions
        if fnmatchcase(action, rule["action"]) and fnmatchcase(resource, rule["resource"])
    ][-1]


def _request(tmp_path: Path, **kwargs) -> AgentSend:
    """One typed `AgentSend` for dossier rendering, role-scoped as in a send."""
    fields: dict = {
        "task": "A reporting feature",
        "workspace": tmp_path,
        "repo_context": "Files:\n- a.py",
        "run_id": "run_1",
    }
    fields.update(kwargs)
    return AgentSend(**fields)


def test_frame_prompt_is_constant_boilerplate() -> None:
    """The argv prompt never grows: round number, inbox path, reminder.

    No payload rides argv — the round's whole input is the inbox file — so
    no input can ever hit the exec argument limit.
    """
    prompt = dossier.frame_prompt("orchestrator", 7)
    assert prompt == (
        "Round 7. Read .openfactory/run/orchestrator/frames/0007-inbox.md "
        "and act on it. Make the OPENFACTORY_RESULT line your entire final "
        "message."
    )
    assert len(prompt) < 220


def test_frames_carry_no_timestamps_only_round_numbers(tmp_path: Path) -> None:
    """The round number in the filename and header is the only ordering mark."""
    inbox = dossier.write_inbox(tmp_path, "tester", 3, _request(tmp_path, brief="Write tests."))
    assert inbox.name == "0003-inbox.md"
    body = inbox.read_text(encoding="utf-8")
    assert body.splitlines()[0] == "# Inbox — round 3 — tester"
    assert "T" not in body.splitlines()[0]  # no timestamp fragment rides the header


def test_round_numbers_count_each_inbox_on_disk(tmp_path: Path) -> None:
    """The frames directory is the round counter — every send of the role
    writes exactly one inbox, corrections and clarifications included."""
    assert dossier.next_round(tmp_path, "orchestrator") == 1
    dossier.write_inbox(tmp_path, "orchestrator", 1, _request(tmp_path))
    assert dossier.next_round(tmp_path, "orchestrator") == 2
    dossier.write_inbox(tmp_path, "orchestrator", 7, _request(tmp_path))
    assert dossier.next_round(tmp_path, "orchestrator") == 8
    # Each role counts its own frames alone.
    assert dossier.next_round(tmp_path, "tester") == 1


def test_delegate_inboxes_carry_the_brief_and_the_reply(tmp_path: Path) -> None:
    inbox = dossier.write_inbox(
        tmp_path,
        "tester",
        1,
        _request(
            tmp_path,
            brief="Write the falsifying tests for the report module.",
            answer="Cover the demo module",
        ),
    )
    text = inbox.read_text(encoding="utf-8")
    assert "## The brief" in text
    assert "Write the falsifying tests for the report module." in text
    assert "## The human's reply" in text
    assert "Cover the demo module" in text
    # The protocol lives in the skill alone; the inbox frames the round.
    assert "OPENFACTORY_RESULT" not in text
    # No reply: the section is absent entirely, and the task never crosses
    # into a delegate's inbox — the brief is the instruction, prompt.md
    # the context around it.
    plain = dossier.write_inbox(
        tmp_path, "implementer", 2, _request(tmp_path, brief="Implement the module.")
    )
    body = plain.read_text(encoding="utf-8")
    assert "## The human's reply" not in body
    assert "A reporting feature" not in body


def test_orchestrator_inboxes_carry_the_routing_contract(tmp_path: Path) -> None:
    task = dossier.write_inbox(tmp_path, "orchestrator", 1, _request(tmp_path))
    body = task.read_text(encoding="utf-8")
    assert "## Task" in body
    assert "A reporting feature" in body
    assert "delegate to the tester or the implementer" in " ".join(body.split()).lower()

    check = dossier.write_inbox(
        tmp_path, "orchestrator", 2, _request(tmp_path, check_report='Check "lint" failed:\nE501')
    )
    body = check.read_text(encoding="utf-8")
    assert "## Check report" in body
    assert "E501" in body
    assert "static checks failed" in body.lower()
    assert "declared paths may be named as pointers" in " ".join(body.split()).lower()

    rejection = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        3,
        _request(tmp_path, review_feedback="tester: tighten the test\nimplementer: none"),
    )
    body = rejection.read_text(encoding="utf-8")
    assert "## Review feedback" in body
    assert "reviewer rejected" in body.lower()
    assert "tester: tighten the test" in body

    conflict = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        4,
        _request(
            tmp_path,
            conflict_report=ConflictReport(
                base_branch="main",
                base_sha="abc",
                head_sha="def",
                conflicts=["app.py"],
                output="conflict",
            ),
        ),
    )
    body = conflict.read_text(encoding="utf-8")
    assert "## Rebase conflict" in body
    assert "Base branch: main" in body
    assert "abc" in body
    assert "def" in body
    assert "app.py" in body
    assert "committing is not available" in " ".join(body.split()).lower()


def test_conflict_inbox_falls_back_gracefully_on_missing_fields(tmp_path: Path) -> None:
    inbox = dossier.write_inbox(
        tmp_path, "orchestrator", 1, _request(tmp_path, conflict_report=ConflictReport())
    )
    body = " ".join(inbox.read_text(encoding="utf-8").split())
    assert "Base branch: the configured base branch" in body
    assert "unknown" in body
    assert "- (none reported)" in body
    assert "The rebase reported no further diagnostics." in body


def test_orchestrator_inboxes_carry_the_delegate_report_back(tmp_path: Path) -> None:
    """The previous delegate's result reaches only the orchestrator's inboxes.

    The section names the role, its summary, and its changed paths — all the
    orchestrator ever sees of that round — and appears on every round type.
    Without a result there is no section, and a delegate's inbox never
    carries one: the barrier is structural.
    """
    result = DelegateResult(
        role="tester",
        summary="Wrote the falsifying tests for the report module.",
        changed_files=["tests/test_factory_report.py"],
    )

    initial = dossier.write_inbox(
        tmp_path, "orchestrator", 1, _request(tmp_path, delegate_result=result)
    )
    body = initial.read_text(encoding="utf-8")
    assert "## The previous delegate round" in body
    assert "Role: tester" in body
    assert "Wrote the falsifying tests for the report module." in body
    assert "tests/test_factory_report.py" in body

    conflict = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        2,
        _request(
            tmp_path,
            conflict_report=ConflictReport(base_branch="main", conflicts=["app.py"]),
            delegate_result=result,
        ),
    )
    assert "## The previous delegate round" in conflict.read_text(encoding="utf-8")

    bare = dossier.write_inbox(tmp_path, "orchestrator", 3, _request(tmp_path))
    assert "## The previous delegate round" not in bare.read_text(encoding="utf-8")

    brief = dossier.write_inbox(
        tmp_path, "implementer", 1, _request(tmp_path, brief="Implement the module.")
    )
    assert "## The previous delegate round" not in brief.read_text(encoding="utf-8")


def test_reviewer_inbox_carries_the_diff_and_the_authoritative_prompt(
    tmp_path: Path,
) -> None:
    diff = "diff --git a/src/demo/factory_report.py b/src/demo/factory_report.py"
    inbox = dossier.write_inbox(tmp_path, "reviewer", 3, _request(tmp_path, diff=diff))
    body = inbox.read_text(encoding="utf-8")

    assert "## The run's diff" in body
    assert diff in body
    assert "authoritative" in body
    # No brief, gate report, or delegate conversation crosses in.
    assert "## The brief" not in body
    assert "## Check report" not in body
    assert "## The previous delegate round" not in body

    plain = dossier.write_inbox(tmp_path, "reviewer", 4, _request(tmp_path, diff=""))
    assert "(the run changed nothing)" in plain.read_text(encoding="utf-8")


def test_planner_inbox_carries_the_interview_rounds(tmp_path: Path) -> None:
    first = dossier.write_inbox(tmp_path, "planner", 1, _request(tmp_path))
    body = first.read_text(encoding="utf-8")
    assert "## The idea" in body
    assert "A reporting feature" in body
    assert "begins your interview" in body

    second = dossier.write_inbox(
        tmp_path, "planner", 2, _request(tmp_path, answer="Target the demo area")
    )
    body = second.read_text(encoding="utf-8")
    assert "## The human's reply" in body
    assert "Target the demo area" in body
    assert "## The idea" in body


def test_correction_rides_its_own_inbox_section(tmp_path: Path) -> None:
    """A protocol correction is factory voice, never the human's (ADR 0032).

    The original round's input follows the correction, and a human note
    riding the answer keeps its own section beside it.
    """
    inbox = dossier.write_inbox(
        tmp_path,
        "orchestrator",
        2,
        _request(
            tmp_path,
            correction=(
                "no usable delegate decision\n\n"
                "Reply with a single valid OPENFACTORY_RESULT line."
            ),
            answer="A note from the human",
        ),
    )
    body = inbox.read_text(encoding="utf-8")
    assert "## Protocol correction" in body
    assert "no usable delegate decision" in body
    assert "## The human's reply" in body
    assert "A note from the human" in body
    assert "## Task" in body
    assert body.index("## Protocol correction") < body.index("## The human's reply")


def test_default_implementer_skill_sets_the_factory_policy() -> None:
    skill = " ".join(DEFAULT_IMPLEMENTER_SKILL.split())
    assert "OpenFactory" in DEFAULT_IMPLEMENTER_SKILL
    assert "keep responses minimal and professional" in DEFAULT_IMPLEMENTER_SKILL
    assert "Do **not** run static checks" in DEFAULT_IMPLEMENTER_SKILL
    assert "The tests are the tester's" in skill
    assert "outside your view" in skill
    assert "Naming a declared test path as a pointer is fine" in skill
    assert "OPENFACTORY_RESULT:" in DEFAULT_IMPLEMENTER_SKILL


def test_default_skill_is_self_contained() -> None:
    """The skill carries everything the agent needs — including the exact
    result-protocol shapes — and never defers to another document."""
    for skill in (DEFAULT_IMPLEMENTER_SKILL, DEFAULT_PLANNER_SKILL):
        assert "OPENFACTORY_RESULT:" in skill
        assert "see the" not in skill
        assert "agent definition" not in skill
    assert '"status":"done"' in DEFAULT_IMPLEMENTER_SKILL
    # The delegates never report changed files: the factory derives them
    # from the workspace, so the protocol carries the summary alone.
    assert '"changed_files"' not in DEFAULT_IMPLEMENTER_SKILL
    # The derivation fact lives once, in Report back.
    assert "The factory derives your changed files" in " ".join(
        DEFAULT_IMPLEMENTER_SKILL.split()
    )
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
    skills = {
        "implementer": DEFAULT_IMPLEMENTER_SKILL,
        "orchestrator": DEFAULT_ORCHESTRATOR_SKILL,
        "tester": DEFAULT_TESTER_SKILL,
        "reviewer": DEFAULT_REVIEWER_SKILL,
        "planner": DEFAULT_PLANNER_SKILL,
    }
    role_names = {
        "implementer": "coding agent",
        "orchestrator": "orchestrator",
        "tester": "tester",
        "reviewer": "reviewer",
        "planner": "planner",
    }
    for name, skill in skills.items():
        assert role_names[name] in skill.lower()
        assert "OPENFACTORY_RESULT:" in skill
        assert "see the" not in skill
        assert "agent definition" not in skill
        assert "no-op" not in skill.lower()
        assert "noop" not in skill.lower()


def test_the_relay_skills_set_their_role_contracts() -> None:
    orchestrator = " ".join(DEFAULT_ORCHESTRATOR_SKILL.split())
    tester = " ".join(DEFAULT_TESTER_SKILL.split())
    reviewer = " ".join(DEFAULT_REVIEWER_SKILL.split())

    assert "route and relay only" in orchestrator.lower()
    # The provenance rule: briefs pass along and sharpen what already
    # exists — requirements, design, code, and tests are never the hub's
    # to invent.
    assert "it never adds requirements, design, code, or tests of your own" in orchestrator.lower()
    assert "organize, extract, and sharpen" in orchestrator.lower()
    assert "delegate" in orchestrator.lower()
    assert "one question per round" in orchestrator
    assert '"role"' in orchestrator
    assert '"brief"' in orchestrator
    assert "tester" in orchestrator and "implementer" in orchestrator
    # The three-way routing: commit is the relay's completion signal, and
    # it is unavailable while a rebase conflict is unresolved.
    assert '"commit"' in orchestrator
    assert '"mr_title"' in orchestrator
    assert "not available while a conflict is unresolved" in orchestrator
    # The decision is a closed option set: the line is the entire final
    # message, an unusable line is corrected once in-session, and a
    # persistent breach escalates instead of failing the run.
    assert "exactly one of three routings" in orchestrator
    assert "entire final message" in orchestrator
    assert "one correction round" in orchestrator
    assert "escalates to the human" in orchestrator
    # The human's escalation note arrives like an answer.
    assert "note for you" in orchestrator

    assert "only at the run's declared test paths" in tester
    assert "workspace_bulk_fs" in tester
    assert "would falsify" in tester
    assert "one question per round" in tester
    # The tester never reports changed files: the factory derives them.
    assert '"changed_files"' not in tester
    assert "you never report them" in tester

    assert "authoritative" in reviewer
    assert "one question per round" in reviewer
    assert '"approved"' in reviewer
    assert '"tester"' in reviewer
    assert '"implementer"' in reviewer
    assert "never reject without naming what must change" in reviewer
    # The verdict is a closed option set with the same correction round
    # and human escalation as the relay's decision.
    assert "entire final message" in reviewer
    assert "one correction round" in reviewer
    assert "escalates to the human" in reviewer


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
    assert models["implementer"]["modelID"] == "implementer"

    write_bundle(workspace, settings, model_bindings={"implementer": "switch/kimi-k3"})
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    switched = config["providers"]["factory"]["models"]["implementer"]
    # The OpenCode alias stays `factory/implementer`; only its binding moves
    # to the gateway's switch namespace.
    assert switched["modelID"] == "switch/kimi-k3"
    assert config["model"] == settings.implementer_model


def test_write_bundle_binds_only_the_switched_agents_alias(tmp_path: Path) -> None:
    """A per-agent switch rewrites exactly one binding: every other agent's
    entry keeps the stable alias, so a switch never reshapes the picker."""
    settings = Settings(_env_file=None)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    write_bundle(
        workspace,
        settings,
        model_bindings={"orchestrator": "switch/kimi-k3"},
        agent="orchestrator",
    )
    config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert models["orchestrator"]["modelID"] == "switch/kimi-k3"
    for alias in ("implementer", "planner", "tester", "reviewer"):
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
    assert set(models) == {"implementer", "planner", "orchestrator", "tester", "reviewer"}
    assert models["implementer"]["name"] == "Factory Implementer"
    assert models["orchestrator"]["name"] == "Factory Orchestrator"
    assert models["tester"]["name"] == "Factory Tester"
    assert models["reviewer"]["name"] == "Factory Reviewer"


def test_only_the_tools_a_role_needs_are_allowed(tmp_path: Path) -> None:
    """Everything else is denied, including tools a later release may add.

    `execute` runs code that can reach the network, and OpenCode exposes a
    scheduler and session control beside it; none was on the old deny list.
    """
    settings = Settings(_env_file=None)
    for agent in AgentRole:
        workspace = tmp_path / agent
        workspace.mkdir()
        write_bundle(workspace, settings, agent=agent)
        config = json.loads((workspace / "opencode.json").read_text(encoding="utf-8"))
        rules = config["permissions"]
        writes = "allow" if agent in ("implementer", "tester") else "deny"

        for tool in ("read", "glob", "grep"):
            assert _effect(rules, tool) == "allow"
        assert _effect(rules, "edit") == writes
        assert _effect(rules, "workspace_bulk_fs") == writes
        for tool in (
            "shell",
            "webfetch",
            "websearch",
            "execute",
            "subagent",
            "question",
            "skill",
            "automation_create",
            "external_directory",
            "a_tool_of_a_later_release",
        ):
            assert _effect(rules, tool) == "deny"
        # The one writable dossier file is the role's own memory.
        run = ".openfactory/run"
        assert _effect(rules, "edit", f"{run}/{agent}/memory.md") == "allow"
        assert _effect(rules, "edit", f"{run}/{agent}/view.md") == "deny"
        assert _effect(rules, "edit", f"{run}/prompt.md") == "deny"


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
    """The orchestrator and the reviewer read and judge; their bundles carry
    their own skills, no mutation tool, and an explicit tool deny."""
    settings = Settings(_env_file=None)
    for agent, skill, alias in (
        ("orchestrator", DEFAULT_ORCHESTRATOR_SKILL, settings.orchestrator_model),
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
        "factory-orchestrator.md",
        "factory-tester.md",
        "factory-reviewer.md",
    }
    # Each definition rides its own alias.
    implementer_md = (agents_dir / "factory-implementer.md").read_text(encoding="utf-8")
    assert "model: factory/implementer" in implementer_md
    planner_md = (agents_dir / "factory-planner.md").read_text(encoding="utf-8")
    assert "model: factory/planner" in planner_md
    orchestrator_md = (agents_dir / "factory-orchestrator.md").read_text(encoding="utf-8")
    assert "model: factory/orchestrator" in orchestrator_md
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
    # Only the planner's binding moves; the implementer alias is untouched.
    assert models["planner"]["modelID"] == "switch/haiku-cheap"
    assert models["implementer"]["modelID"] == "implementer"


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
    result = await _agent_send(
        agent,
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

    config = json.loads((agent.runtime.view_dir("run_1", "implementer") / "opencode.json").read_text(encoding="utf-8"))
    switched = config["providers"]["factory"]["models"]["implementer"]
    assert switched["modelID"] == "switch/kimi-k3"
    # And the session key covers every agent's alias plus the switched model.
    assert keys.issued[0][3] == ["implementer", "planner", "orchestrator", "tester", "reviewer", "switch/*"]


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
    await _agent_send(
        agent,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    config = json.loads((agent.runtime.view_dir("run_1", "implementer") / "opencode.json").read_text(encoding="utf-8"))
    switched = config["providers"]["factory"]["models"]["implementer"]
    assert switched["modelID"] == "implementer"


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
    result = await _agent_send(
        agent,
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
    # The argv prompt is constant boilerplate; the round lives in the inbox.
    prompt = command[-1]
    assert prompt == dossier.frame_prompt("planner", 1)
    inbox = (workspace / ".openfactory" / "run" / "planner" / "frames" / "0001-inbox.md")
    body = inbox.read_text(encoding="utf-8")
    assert "## The idea" in body
    assert "A reporting feature" in body
    # And the question the agent asked is archived in the round's outbox.
    outbox = (workspace / ".openfactory" / "run" / "planner" / "frames" / "0001-outbox.md")
    outbox_body = outbox.read_text(encoding="utf-8")
    assert '"status": "question"' in outbox_body
    assert "the human" in outbox_body

    config = json.loads((agent.runtime.view_dir("run_1", "planner") / "opencode.json").read_text(encoding="utf-8"))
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
    result = await _agent_send(
        agent,
        handle,
        task="A reporting feature",
        answer="Target the demo area",
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"
    proposal = result.payload.proposal
    assert proposal is not None
    assert proposal.goal_title == "Add a report"
    assert proposal.plan == "1. Add it."
    assert [item.model_dump() for item in proposal.items] == [
        {"title": "Add a report", "contribution": "Add factory_report.py"}
    ]

    config = json.loads((agent.runtime.view_dir("run_1", "planner") / "opencode.json").read_text(encoding="utf-8"))
    models = config["providers"]["factory"]["models"]
    assert models["planner"]["modelID"] == "switch/haiku-cheap"
    assert models["implementer"]["modelID"] == "implementer"


async def test_agent_send_orchestrator_uses_the_orchestrator_role(tmp_path: Path) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Delegating."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"Delegated the round",'
        '"delegate":{"role":"implementer","brief":"Implement the report module in the source view."}}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, store=_StubStore(model=None), agent="orchestrator")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_1", emit=_quiet)
    result = await _agent_send(
        agent,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    assert result.status == "done"
    assert result.payload.delegate == DelegateDecision(
        role="implementer",
        brief="Implement the report module in the source view.",
    )

    command = sandbox.calls[0]["command"]
    assert "factory-orchestrator" in command
    assert settings.orchestrator_model in command
    # Constant boilerplate on argv; the round is the inbox file, and the
    # hub alone carries the peers' contracts beside its own dossier.
    prompt = command[-1]
    assert prompt == dossier.frame_prompt("orchestrator", 1)
    inbox = (workspace / ".openfactory" / "run" / "orchestrator" / "frames" / "0001-inbox.md")
    body = inbox.read_text(encoding="utf-8")
    assert "## Task" in body
    assert "Add a report" in body
    peers = workspace / ".openfactory" / "run" / "orchestrator" / "peers"
    assert (peers / "tester.md").is_file()
    assert (peers / "implementer.md").is_file()
    assert not (peers / "reviewer.md").exists()

    config = json.loads((agent.runtime.view_dir("run_1", "orchestrator") / "opencode.json").read_text(encoding="utf-8"))
    assert config["default_agent"] == "factory-orchestrator"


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
    result = await _agent_send(
        reviewer,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        diff="diff --git a/src/demo/factory_report.py b/src/demo/factory_report.py",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    # The verdict rides the result typed: a boolean approved, no feedback.
    assert result.status == "done"
    verdict = result.payload
    assert verdict.approved is True
    assert verdict.feedback is None

    command = sandbox.calls[0]["command"]
    assert "factory-reviewer" in command
    assert settings.reviewer_model in command
    prompt = command[-1]
    # The judged round carries only the authoritative prompt and the diff,
    # and both live in the inbox — never on argv.
    assert prompt == dossier.frame_prompt("reviewer", 1)
    inbox = (workspace / ".openfactory" / "run" / "reviewer" / "frames" / "0001-inbox.md")
    body = inbox.read_text(encoding="utf-8")
    assert "## The run's diff" in body
    assert "diff --git a/src/demo/factory_report.py" in body
    assert "authoritative" in body
    assert "## The brief" not in body
    assert "## Check report" not in body
    # The prompt itself is the shared context file, not inbox content.
    prompt_md = (workspace / ".openfactory" / "run" / "prompt.md").read_text(encoding="utf-8")
    assert "Add a report" in prompt_md




async def test_agent_send_rejection_sections_select_the_orchestrator_prompt(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    sandbox = _StubSandbox(_settings(tmp_path), [_ok_result()])
    settings = _settings(tmp_path)
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    orchestrator = OpenCodeAgent(settings, agent="orchestrator")
    orchestrator.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)
    handle = await orchestrator.open("run_1", emit=_quiet)
    await _agent_send(
        orchestrator,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        review_feedback="tester: none\nimplementer: Cover the report module's error behavior.",
        workspace=workspace,
        repo_context="Files:\n- a.py",
        emit=_quiet,
    )

    prompt = sandbox.calls[0]["command"][-1]
    assert prompt == dossier.frame_prompt("orchestrator", 1)
    inbox = (workspace / ".openfactory" / "run" / "orchestrator" / "frames" / "0001-inbox.md")
    body = inbox.read_text(encoding="utf-8")
    assert "## Review feedback" in body
    assert "reviewer rejected" in body.lower()
    assert "tester: none" in body
    assert "implementer: Cover the report module's error behavior." in body
    assert "declared paths may be named as pointers" in " ".join(body.split()).lower()
    assert "## Task" not in body

async def test_agent_send_embeds_the_relayed_brief_in_the_implementers_prompt(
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
    await _agent_send(
        agent,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        brief="Implement the report module in the source view only.",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    prompt = sandbox.calls[0]["command"][-1]
    assert prompt == dossier.frame_prompt("implementer", 1)
    inbox = (workspace / ".openfactory" / "run" / "implementer" / "frames" / "0001-inbox.md")
    body = inbox.read_text(encoding="utf-8")
    assert "## The brief" in body
    assert "Implement the report module in the source view only." in body
    assert "## The previous delegate round" not in body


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
        run_id,  # noqa: ARG002
        on_line=None,  # noqa: ARG002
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

    async def get_agent_model(self, agent: str) -> str | None:  # noqa: ARG002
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
    assert keys.issued[0][3] == ["implementer", "planner", "orchestrator", "tester", "reviewer", "switch/*"]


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
    result = await _agent_send(
        agent,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        brief="Fix the lint issue in the report module.",
        workspace=workspace,
        repo_context="Files:",
        emit=_quiet,
        run_id="run_1",
    )

    assert result.status == "done"
    assert result.payload.summary == "fixed"
    assert result.payload.changed_files == ["a.py"]
    command = sandbox.calls[0]["command"]
    assert "--session" in command
    assert handle.session_id in command
    # The relayed brief is what continues the session — as the inbox file.
    inbox = workspace / ".openfactory" / "run" / "implementer" / "frames" / "0001-inbox.md"
    assert "Fix the lint issue in the report module." in inbox.read_text(encoding="utf-8")

    # A rate-limited send maps to the structured status.
    sandbox.results.append(
        SandboxResult(
            1,
            '{"type":"error","error":{"message":"429 rate limit"}}',
            "",
            [],
        )
    )
    limited = await _agent_send(
        agent,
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
    fails closed: neither delegate runs without its barrier.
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
    await _agent_send(
        tester,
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
        (tester.runtime.view_dir("run_1", "tester") / ".opencode" / "workspace-fs.scope.json").read_text(encoding="utf-8")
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
    await _agent_send(
        implementer,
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
        (implementer.runtime.view_dir("run_2") / ".opencode" / "workspace-fs.scope.json").read_text(encoding="utf-8")
    )
    assert scope["role"] == "implementer"
    assert scope["allow"] == ["**"]
    # The declared test path leads the deny list; the factory's own
    # protected paths are merged in behind it, exactly as for the tester.
    assert scope["deny"][0] == "tests/**"
    for protected in (".git/**", ".opencode/**", "AGENTS.md", "openfactory.yaml"):
        assert protected in scope["deny"]
    config = json.loads((implementer.runtime.view_dir("run_2") / "opencode.json").read_text(encoding="utf-8"))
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

    # A manifest the run itself broke: there is no barrier to build a view
    # from, so the round fails without starting a container.
    (workspace / "openfactory.yaml").write_text("apps: [\n", encoding="utf-8")
    handle = await tester.open("run_3", emit=_quiet)
    broken = await _agent_send(
        tester,
        handle,
        task="Cover the report module",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
        run_id="run_3",
    )
    assert broken.status == "error"
    assert "could not read openfactory.yaml" in broken.error
    assert len(sandbox.calls) == 2


async def test_agent_send_conflict_report_selects_the_orchestrator_prompt(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    done_stream = (
        '{"type":"text","part":{"type":"text","text":"Resolved."}}\n'
        'OPENFACTORY_RESULT: {"status":"done","summary":"resolved",'
        '"delegate":{"role":"implementer","brief":"Resolve the reported conflicts in app.py."}}'
    )
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, done_stream + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, agent="orchestrator")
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
    result = await _agent_send(
        agent,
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
    assert result.payload.delegate is not None
    command = sandbox.calls[0]["command"]
    prompt = command[-1]
    # The conflict report selects the inbox's shape, never the argv prompt.
    assert prompt == dossier.frame_prompt("orchestrator", 1)
    inbox = (workspace / ".openfactory" / "run" / "orchestrator" / "frames" / "0001-inbox.md")
    body = inbox.read_text(encoding="utf-8")
    assert "## Rebase conflict" in body
    assert "app.py" in body
    assert "lib/util.py" in body
    assert "abc123def456" in body
    assert "## The human's reply" in body
    assert "## Check report" not in body
    assert "## Task" not in body


async def test_agent_send_conflict_round_reuses_the_session_handle(
    tmp_path: Path,
) -> None:
    keys = _StubKeys()
    implemented = 'OPENFACTORY_RESULT: {"status":"done","summary":"ok","delegate":{"role":"implementer","brief":"Do it."}}'
    resolved = 'OPENFACTORY_RESULT: {"status":"done","summary":"ok","delegate":{"role":"implementer","brief":"Resolve conflict."}}'
    sandbox = _StubSandbox(
        _settings(tmp_path),
        [SandboxResult(0, implemented + "\n", "", []), SandboxResult(0, resolved + "\n", "", [])],
    )
    settings = _settings(tmp_path)
    agent = OpenCodeAgent(settings, agent="orchestrator")
    agent.runtime = AgentRuntime(settings, keys=keys, sandbox=sandbox)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    first = await agent.open("run_1", emit=_quiet)
    await _agent_send(
        agent,
        first,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    second = await agent.open("run_1", emit=_quiet)
    assert second.session_id == first.session_id
    assert len(keys.issued) == 1
    await _agent_send(
        agent,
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
    assert sandbox.calls[0]["volumes"] == sandbox.calls[1]["volumes"]
    # Round 1 framed the task; the conflict round is round 2 of the same
    # session, each named by its own inbox file.
    assert sandbox.calls[0]["command"][-1] == dossier.frame_prompt("orchestrator", 1)
    assert sandbox.calls[1]["command"][-1] == dossier.frame_prompt("orchestrator", 2)
    second_inbox = (workspace / ".openfactory" / "run" / "orchestrator" / "frames" / "0002-inbox.md")
    assert "## Rebase conflict" in second_inbox.read_text(encoding="utf-8")


# ── deterministic conflict paths through the fake agents ─────────────────────


async def test_fake_orchestrator_delegates_a_conflict_round(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, testing=True)
    agent = FakeOrchestratorAgent(settings)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "app.py").write_text("conflicted\n", encoding="utf-8")
    report = ConflictReport(
        base_branch="main",
        base_sha="abc123def456",
        head_sha="fed654",
        conflicts=["app.py", "gone.py"],
        output="the rebase onto origin/main stopped with conflicts",
    )
    handle = await agent.open("run_conflict", emit=_quiet)
    result = await _agent_send(
        agent,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        conflict_report=report,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )

    assert result.status == "done"
    decision = result.payload.delegate
    assert decision is not None
    assert decision.role == "implementer"
    assert agent.sent_conflicts == [report]
    assert agent.opened == ["run_conflict"]


async def test_fake_orchestrator_conflict_round_reuses_the_same_handle(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, testing=True)
    agent = FakeOrchestratorAgent(settings)

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    handle = await agent.open("run_conflict", emit=_quiet)
    first = await _agent_send(
        agent,
        handle,
        task="Add a report",
        answer=None,
        check_report=None,
        workspace=workspace,
        repo_context="",
        emit=_quiet,
    )
    second = await _agent_send(
        agent,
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
    assert agent.opened == ["run_conflict"]
    assert agent.sent_conflicts == [None, ConflictReport(base_branch="main", conflicts=["app.py"])]


async def test_fake_planner_accepts_the_conflict_contract_argument(
    tmp_path: Path,
) -> None:
    settings = Settings(_env_file=None, testing=True)
    planner = FakePlannerAgent(settings, ask=True)
    handle = await planner.open("run_plan", emit=_quiet)
    result = await _agent_send(
        planner,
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


async def _quiet(*args, **kwargs) -> None:  # noqa: ARG001
    return None


class _WorkingSandbox(_StubSandbox):
    """A sandbox whose agent edits what it can see, then ends as scripted."""

    async def run(self, workspace, command, **kwargs):
        self.seen = sorted(
            str(path.relative_to(workspace)) for path in workspace.rglob("*") if path.is_file()
        )
        (workspace / "src" / "demo" / "app.py").write_text("x = 2\n", encoding="utf-8")
        memory = workspace / ".openfactory" / "run" / "implementer" / "memory.md"
        memory.write_text("R1: raised x", encoding="utf-8")
        return await super().run(workspace, command, **kwargs)


@pytest.mark.parametrize("returncode", [0, 1])
async def test_the_agent_works_in_its_view_and_only_its_changes_return(
    tmp_path: Path, returncode: int
) -> None:
    """The container mounts the role's view, so what it hides cannot leak.

    The tests were once hidden by tool rules alone, which the search tool
    ignored. The factory's files live in the view too: a repository's own
    `AGENTS.md` used to be overwritten in the workspace and committed. A
    failed round keeps its edits for the retry.
    """
    workspace = tmp_path / "workspace"
    for rel, content in {
        "src/demo/app.py": "x = 1\n",
        "tests/test_app.py": "HIDDEN = True\n",
        "AGENTS.md": "the repository's own\n",
        "opencode.json": '{"theirs": true}',
        ".opencode/plugins/theirs.ts": "theirs",
        "openfactory.yaml": "apiVersion: openfactory/v1\napps:\n  demo:\n"
        "    path: src/demo\n    tests:\n      - tests/**\n",
    }.items():
        (workspace / rel).parent.mkdir(parents=True, exist_ok=True)
        (workspace / rel).write_text(content, encoding="utf-8")
    settings = _settings(tmp_path)
    sandbox = _WorkingSandbox(settings, [SandboxResult(returncode, "", "", [])])
    agent = OpenCodeAgent(settings)
    agent.runtime = AgentRuntime(settings, keys=_StubKeys(), sandbox=sandbox)
    handle = await agent.open("run_1", emit=_quiet)

    await _agent_send(
        agent,
        handle,
        task="Raise x",
        answer=None,
        check_report=None,
        brief="Raise x.",
        workspace=workspace,
        repo_context="",
        emit=_quiet,
        run_id="run_1",
    )

    assert sandbox.calls[0]["workspace"] == agent.runtime.view_dir("run_1")
    assert "src/demo/app.py" in sandbox.seen
    assert not {"tests/test_app.py", "openfactory.yaml", ".opencode/plugins/theirs.ts"} & set(
        sandbox.seen
    )
    assert (workspace / "src/demo/app.py").read_text(encoding="utf-8") == "x = 2\n"
    assert (workspace / "tests/test_app.py").read_text(encoding="utf-8") == "HIDDEN = True\n"
    assert (workspace / "AGENTS.md").read_text(encoding="utf-8") == "the repository's own\n"
    assert (workspace / "opencode.json").read_text(encoding="utf-8") == '{"theirs": true}'
    run = workspace / ".openfactory" / "run" / "implementer"
    assert (run / "memory.md").read_text(encoding="utf-8") == "R1: raised x"
    assert "R1: raised x" in (run / "frames" / "0001-outbox.md").read_text(encoding="utf-8")
