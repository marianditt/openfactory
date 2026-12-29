"""The result line every agent ends a round with, parsed into a typed result."""

import json

import pytest

from openfactory.agents.base import AgentFailure, AgentRole
from openfactory.agents.protocol import parse_result
from openfactory.models import CommitDecision, DelegateDecision


def test_parses_sentinel() -> None:
    text = 'Some output\nOPENFACTORY_RESULT: {"status":"question","question":"Which DB?"}'
    result = parse_result(text, agent=AgentRole.IMPLEMENTER)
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
        'sonar-scanner in the existing gate sandbox before the implementation reviewer."}}'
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
                "sonar-scanner in the existing gate sandbox before the implementation reviewer."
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
    result = parse_result(text, agent=AgentRole.IMPLEMENTER)
    assert result.status == "done"
    assert result.payload.summary == "ok"
    assert result.payload.changed_files == ["a.py"]


def test_parses_the_planner_plan() -> None:
    # The planner's result carries the structured plan; the whole proposal
    # validates at once, so a malformed item cannot silently drop a step.
    text = (
        'Plan ready.\nOPENFACTORY_RESULT: {"status":"done",'
        '"goal_title":"Add reporting","plan":"1. Add the module.",'
        '"items":[{"title":"Add a report","contribution":'
        '"Add factory_report.py\\n\\nAcceptance criteria:\\n- The report prints"}]}'
    )
    result = parse_result(text, agent=AgentRole.PLANNER)
    assert result.status == "done"
    proposal = result.payload.proposal
    assert proposal is not None
    assert proposal.goal_title == "Add reporting"
    assert proposal.plan == "1. Add the module."
    assert [item.model_dump() for item in proposal.items] == [
        {
            "title": "Add a report",
            "contribution": (
                "Add factory_report.py\n\nAcceptance criteria:\n- The report prints"
            ),
        }
    ]

    malformed = parse_result(
        text.replace('prints"}]', 'prints"},"junk","not-a-dict"]'),
        agent=AgentRole.PLANNER,
    )
    assert malformed.status == "done"
    assert malformed.payload.proposal is None
    assert not malformed.payload.completed()


@pytest.mark.parametrize("approved", [True, False])
def test_parses_the_plan_reviewer_verdict(approved: bool) -> None:
    line = {"status": "done", "approved": approved}
    if not approved:
        line["feedback"] = {"planner": "Name the error behaviour."}
    result = parse_result(
        f"OPENFACTORY_RESULT: {json.dumps(line)}", agent=AgentRole.PLAN_REVIEWER
    )
    assert result.status == "done"
    assert result.payload.approved is approved


def test_an_error_without_a_message_still_parses() -> None:
    """A malformed line never crashes the parse; a message is filled in."""
    errored = parse_result('OPENFACTORY_RESULT: {"status":"error"}', agent=AgentRole.IMPLEMENTATION_REVIEWER)
    assert isinstance(errored, AgentFailure)
    assert errored.error == "the agent reported an error without a message"


def test_an_unknown_status_reads_as_done_and_fails_validation_downstream() -> None:
    # A status outside the closed set cannot exist on a typed result; it
    # parses as done, whose incomplete payload is then corrected once
    # in-session and escalates to the human at the consuming node if still
    # unusable.
    weird = parse_result('OPENFACTORY_RESULT: {"status":"banana"}', agent=AgentRole.ORCHESTRATOR)
    assert weird.status == "done"
    assert not weird.payload.completed()


def test_degrades_to_prose() -> None:
    done = parse_result("Implemented it.", agent=AgentRole.IMPLEMENTER)
    assert done.status == "done"
    assert done.payload.summary == "Implemented it."
