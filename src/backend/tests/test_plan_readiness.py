"""Plan readiness: the plan reviewer gates the human, and issues are complete."""

import json
import re

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from support import graph_runner, new_plan_run, pending_interrupts, register_fakes

from openfactory.agents.base import AgentRole
from openfactory.agents.protocol import parse_result
from openfactory.automation.plan import PLAN_FILE, PLAN_REVISE
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.models import InterruptKind, RunStatus
from openfactory.store import Store
from openfactory.testing import FakeIssueTracker, FakePlannerAgent, FakePlanReviewerAgent

register_fakes()

APPROVE = {"approved": True}
FEEDBACK = "Name the error behaviour of describe() before this plan is ready."
REJECT = {"approved": False, "feedback": {"planner": FEEDBACK}}

TITLES = ["Add the report module", "Expose the report command", "Document the report"]
PLAN = (
    "1. Add the report module.\n"
    "2. Expose the report command.\n"
    "3. Document the report."
)
CRITERIA = [
    "describe() returns the report summary",
    "the report command exits with status 0",
    "the README shows a report example",
]


def _item(index: int, depends_on: str | None = None) -> dict[str, str]:
    contribution = (
        f"Deliver step {index + 1}.\n\nAcceptance criteria:\n- {CRITERIA[index]}"
    )
    if depends_on:
        contribution += f'\n\nDepends on "{depends_on}"'
    return {"title": TITLES[index], "contribution": contribution}


THREE = (_item(0), _item(1), _item(2))


@pytest.fixture
def settings(demo_settings) -> Settings:
    settings = demo_settings(repo_connector="fixture", issue_tracker="fake")
    settings.ensure_dirs()
    return settings


@pytest.fixture(autouse=True)
def _fresh_tracker():
    def clear() -> None:
        FakeIssueTracker.filed.clear()
        FakeIssueTracker.fail_titles.clear()
        FakeIssueTracker.warning_titles.clear()

    clear()
    yield
    clear()


@pytest.fixture
async def store(settings: Settings) -> Store:
    store = Store(settings.db_path)
    await store.init()
    return store


@pytest.fixture
async def checkpointer(settings: Settings):
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as saver:
        yield saver


class PlanReviewer(FakePlanReviewerAgent):
    """The fake plan reviewer with scripted verdicts; the last one repeats."""

    def __init__(self, settings: Settings, *verdicts: dict) -> None:
        super().__init__(settings)
        self.verdicts = list(verdicts or (APPROVE,))
        self.corrections: list[str | None] = []

    async def send(self, *, request, emit):  # noqa: ARG002
        self.corrections.append(request.for_role(AgentRole.PLAN_REVIEWER).correction)
        index = min(len(self.corrections), len(self.verdicts)) - 1
        line = {"status": "done", **self.verdicts[index]}
        return parse_result(
            f"OPENFACTORY_RESULT: {json.dumps(line)}", agent=AgentRole.PLAN_REVIEWER
        )


class RecordingPlanner(FakePlannerAgent):
    """The planner, answering from a script whose last entry repeats.

    It remembers each round's answer and review feedback.
    """

    def __init__(self, settings: Settings, *lines: dict) -> None:
        super().__init__(settings, ask=False)
        self.lines = list(lines or (_proposal(_item(0), _item(1)),))
        self.answers: list[str | None] = []
        self.feedback: list[object] = []

    async def send(self, *, request, emit):  # noqa: ARG002
        self.answers.append(request.for_role(AgentRole.PLANNER).answer)
        self.feedback.append(request.review_feedback)
        line = self.lines[min(len(self.answers), len(self.lines)) - 1]
        return parse_result(
            f"OPENFACTORY_RESULT: {json.dumps(line)}", agent=AgentRole.PLANNER
        )


def _proposal(*items: dict[str, str], plan: str = PLAN) -> dict:
    return {"status": "done", "goal_title": "Reporting", "plan": plan, "items": list(items)}


def _runner(settings, store, checkpointer, planner, implementation_reviewer) -> GraphRunner:
    return graph_runner(
        settings,
        store,
        checkpointer,
        planner=planner,
        plan_reviewer=implementation_reviewer,
    )


async def _proceed(store: Store, runner: GraphRunner, run_id: str):
    """Execute until the next pause; return the one pending decision, if any."""
    claimed = await store.claim_next()
    assert claimed is not None, "the run is not queued to continue"
    await runner.execute(claimed)
    pending = await pending_interrupts(store, run_id)
    assert len(pending) <= 1
    return pending[0] if pending else None


async def _answer(store, runner, run_id: str, interrupt, *answer: str):
    """Give the choice or text, and optionally a remark beside it."""
    await store.answer_interrupt(run_id, interrupt.id, *answer)
    return await _proceed(store, runner, run_id)


async def _first_pause(settings, store, checkpointer, planner, reviewer):
    """Start a plan run and execute it up to its first pause."""
    runner = _runner(settings, store, checkpointer, planner, reviewer)
    run = await new_plan_run(store)
    return await _proceed(store, runner, run.id)


def _section(body: str, heading: str) -> str:
    """The text under the one level-2 heading matching ``heading``."""
    found = list(re.finditer(rf"(?m)^## +(?:{heading})\b.*$", body))
    assert len(found) == 1, f"expected one '## {heading}' heading in:\n{body}"
    rest = body[found[0].end() :]
    following = re.search(r"(?m)^## ", rest)
    return rest[: following.start()] if following else rest


HEADINGS = ("Plan", "Scope", "Out of scope", "Dependencies")


async def _file(settings, store, checkpointer, proposal: dict):
    """Approve and confirm a proposal; return the filed bodies and links."""
    runner = _runner(
        settings,
        store,
        checkpointer,
        RecordingPlanner(settings, proposal),
        PlanReviewer(settings),
    )
    run = await new_plan_run(store)
    confirm = await _proceed(store, runner, run.id)
    assert confirm is not None and confirm.kind is InterruptKind.PLAN_CONFIRM
    assert await _answer(store, runner, run.id, confirm, PLAN_FILE) is None
    assert len(FakeIssueTracker.filed) == len(proposal["items"])
    finished = await store.get_run(run.id)
    return [issue["body"] for issue in FakeIssueTracker.filed], finished.issue_links


# ── the readiness gate ──────────────────────────────────────────────────────


async def test_a_rejected_proposal_never_reaches_the_human(
    settings, store, checkpointer
) -> None:
    implementation_reviewer = PlanReviewer(settings, REJECT)
    runner = _runner(
        settings, store, checkpointer, RecordingPlanner(settings), implementation_reviewer
    )
    run = await new_plan_run(store)

    pause = await _proceed(store, runner, run.id)

    assert implementation_reviewer.corrections, "the plan reviewer never judged the proposal"
    assert pause is None or pause.kind is not InterruptKind.PLAN_CONFIRM
    assert FakeIssueTracker.filed == []


async def test_an_approved_proposal_reaches_the_human(
    settings, store, checkpointer
) -> None:
    planner = RecordingPlanner(settings)
    implementation_reviewer = PlanReviewer(settings, APPROVE)

    pause = await _first_pause(settings, store, checkpointer, planner, implementation_reviewer)

    assert len(implementation_reviewer.corrections) == 1
    assert len(planner.answers) == 1
    assert pause is not None and pause.kind is InterruptKind.PLAN_CONFIRM


async def test_a_rejection_returns_to_the_planner_with_the_feedback(
    settings, store, checkpointer
) -> None:
    planner = RecordingPlanner(settings)
    implementation_reviewer = PlanReviewer(settings, REJECT, APPROVE)

    pause = await _first_pause(settings, store, checkpointer, planner, implementation_reviewer)

    assert len(implementation_reviewer.corrections) == 2
    assert len(planner.feedback) == 2
    assert not planner.feedback[0]
    assert FEEDBACK in str(planner.feedback[1])
    # The first and only prompt is for the approved revision.
    assert pause is not None and pause.kind is InterruptKind.PLAN_CONFIRM


@pytest.mark.parametrize(
    "verdict",
    [{"approved": False}, {"approved": False, "feedback": {}}],
    ids=["missing", "empty"],
)
async def test_a_rejection_without_feedback_is_a_protocol_breach(
    settings, store, checkpointer, verdict
) -> None:
    planner = RecordingPlanner(settings)
    implementation_reviewer = PlanReviewer(settings, verdict)

    pause = await _first_pause(settings, store, checkpointer, planner, implementation_reviewer)

    assert pause is not None and pause.kind.value == "escalation"
    assert pause.payload["origin"] == "protocol_breach"
    # Corrected once in the implementation reviewer's session; the planner saw no rejection.
    assert len(implementation_reviewer.corrections) == 2
    assert implementation_reviewer.corrections[0] is None
    assert implementation_reviewer.corrections[1]
    assert len(planner.answers) == 1
    assert FakeIssueTracker.filed == []


async def test_the_rejection_limit_escalates_to_the_human(
    settings, store, checkpointer
) -> None:
    class CountingReviewer(FakePlanReviewerAgent):
        sends = 0

        async def send(self, *, request, emit):
            self.sends += 1
            return await super().send(request=request, emit=emit)

    def reject(feedback: str) -> dict:
        return {"approved": False, "feedback": {"planner": feedback}}

    settings.attempts = 2
    planner = RecordingPlanner(settings)
    implementation_reviewer = CountingReviewer(
        settings,
        script=[
            reject("first objection"),
            APPROVE,
            reject("second objection"),
            reject("third objection"),
            reject("fourth objection"),
        ],
    )
    runner = _runner(settings, store, checkpointer, planner, implementation_reviewer)
    run = await new_plan_run(store)

    def assert_escalation(pause) -> None:
        assert pause is not None and pause.kind is InterruptKind.ESCALATION
        assert pause.payload["origin"] == "plan_reviewer"
        assert pause.title == "The plan reviewer keeps rejecting"
        assert pause.payload["choices"] == ["Continue", "Cancel"]

    # One rejection, then an approval, which must not reset the count.
    confirm = await _proceed(store, runner, run.id)
    assert confirm is not None and confirm.kind is InterruptKind.PLAN_CONFIRM
    question = await _answer(store, runner, run.id, confirm, PLAN_REVISE)
    escalation = await _answer(store, runner, run.id, question, "Narrow the plan")

    # The second rejection is the limit: no further planner turn.
    assert_escalation(escalation)
    assert implementation_reviewer.sends == 3
    assert len(planner.answers) == 3

    # Continue hands the last feedback to the planner with a fresh count, so
    # it takes two more rejections to ask the human again.
    again = await _answer(store, runner, run.id, escalation, "Continue")
    assert_escalation(again)
    assert "second objection" in str(planner.feedback[3])
    assert implementation_reviewer.sends == 5
    assert len(planner.answers) == 5

    assert await _answer(store, runner, run.id, again, "Cancel") is None
    assert (await store.get_run(run.id)).status is RunStatus.CANCELLED
    assert len(planner.answers) == 5
    assert FakeIssueTracker.filed == []


# ── the human's decision ────────────────────────────────────────────────────


async def test_only_the_file_choice_files_and_refining_returns_to_the_planner(
    settings, store, checkpointer
) -> None:
    planner = RecordingPlanner(settings)
    implementation_reviewer = PlanReviewer(settings)
    runner = _runner(settings, store, checkpointer, planner, implementation_reviewer)
    run = await new_plan_run(store)

    confirm = await _proceed(store, runner, run.id)
    assert confirm.kind is InterruptKind.PLAN_CONFIRM
    assert confirm.payload["choices"] == ["File the issues", "Keep refining"]
    assert (PLAN_FILE, PLAN_REVISE) == ("File the issues", "Keep refining")
    assert FakeIssueTracker.filed == []

    question = await _answer(store, runner, run.id, confirm, "Keep refining")
    assert question.kind is InterruptKind.AGENT_QUESTION
    assert FakeIssueTracker.filed == []

    again = await _answer(store, runner, run.id, question, "Split the second step")
    assert again.kind is InterruptKind.PLAN_CONFIRM
    assert "Split the second step" in planner.answers[-1]
    assert len(implementation_reviewer.corrections) == 2, "the revision was not judged again"
    assert FakeIssueTracker.filed == []

    assert await _answer(store, runner, run.id, again, "File the issues") is None
    assert len(FakeIssueTracker.filed) == 2


async def test_a_remark_with_keep_refining_is_the_feedback(settings, store, checkpointer) -> None:
    planner = RecordingPlanner(settings)
    reviewer = PlanReviewer(settings)
    runner = _runner(settings, store, checkpointer, planner, reviewer)
    run = await new_plan_run(store)
    confirm = await _proceed(store, runner, run.id)

    again = await _answer(
        store, runner, run.id, confirm, "Keep refining", "Split the second step"
    )

    assert again.kind is InterruptKind.PLAN_CONFIRM, "it asked for the feedback again"
    assert planner.answers[-1] == (
        "The human reviewed the proposed plan and said: Split the second step"
    )
    # Filing without a remark does not repeat the one that was feedback.
    await _answer(store, runner, run.id, again, "File the issues")
    assert not any("## Remark" in issue["body"] for issue in FakeIssueTracker.filed)


async def test_a_remark_with_the_confirmation_is_on_every_issue(
    settings, store, checkpointer
) -> None:
    runner = _runner(
        settings, store, checkpointer, RecordingPlanner(settings), PlanReviewer(settings)
    )
    run = await new_plan_run(store)
    confirm = await _proceed(store, runner, run.id)

    await _answer(store, runner, run.id, confirm, "File the issues", "Use the *short* names")

    assert len(FakeIssueTracker.filed) == 2
    for issue in FakeIssueTracker.filed:
        assert _section(issue["body"], "Remark").strip().endswith("Use the *short* names")


# ── the issue body ──────────────────────────────────────────────────────────


async def test_every_body_has_the_four_sections_in_order(
    settings, store, checkpointer
) -> None:
    bodies, _ = await _file(settings, store, checkpointer, _proposal(*THREE))
    for body in bodies:
        positions = []
        for heading in HEADINGS:
            _section(body, heading)
            positions.append(re.search(rf"(?m)^## +{heading}\b", body).start())
        assert positions == sorted(positions)
        plan = _section(body, "Plan")
        for line in PLAN.splitlines():
            assert line in plan


async def test_every_body_ends_with_the_drafted_line(
    settings, store, checkpointer
) -> None:
    bodies, _ = await _file(settings, store, checkpointer, _proposal(*THREE))
    for body in bodies:
        assert body.rstrip().endswith("_Drafted by OpenFactory._")


async def test_headings_in_planner_text_are_demoted(
    settings, store, checkpointer
) -> None:
    item = _item(0)
    item["contribution"] = "## Notes\nKeep it small.\n\n" + item["contribution"]
    plan = PLAN + "\n\n## Risks\nThe format may change."

    bodies, _ = await _file(settings, store, checkpointer, _proposal(item, plan=plan))

    assert not re.search(r"(?m)^ {0,3}## +(?:Notes|Risks)\b", bodies[0])
    for heading, text in (("Plan", "Risks"), ("Scope", "Notes")):
        assert re.search(rf"(?m)^###+ +{text}\b", _section(bodies[0], heading))


async def test_the_scope_names_the_step_and_its_acceptance_criteria(
    settings, store, checkpointer
) -> None:
    bodies, _ = await _file(settings, store, checkpointer, _proposal(*THREE))
    for index, body in enumerate(bodies):
        scope = _section(body, "Scope")
        assert re.search(rf"(?i)\bstep {index + 1}\b", scope)
        marker = re.search(r"(?i)acceptance criteria", scope)
        assert marker, f"no acceptance criteria in:\n{scope}"
        listed = re.findall(r"(?m)^\s*(?:[-*+]|\d+\.) +(.+)$", scope[marker.end() :])
        assert any(CRITERIA[index] in entry for entry in listed)
        for other, criterion in enumerate(CRITERIA):
            if other != index:
                assert criterion not in scope


async def test_out_of_scope_names_the_other_steps(
    settings, store, checkpointer
) -> None:
    bodies, _ = await _file(settings, store, checkpointer, _proposal(*THREE))
    for index, body in enumerate(bodies):
        out = _section(body, "Out of scope")
        assert re.search(r"(?i)separate|ticket|issue", out)
        for other, title in enumerate(TITLES):
            assert (title in out) is (other != index)


async def test_a_dependency_is_named_in_the_dependencies_section(
    settings, store, checkpointer
) -> None:
    dependent = _item(1, depends_on=TITLES[0])
    bodies, links = await _file(
        settings, store, checkpointer, _proposal(_item(0), dependent, _item(2))
    )
    needed = rf"{re.escape(TITLES[0])}|#{links[0].number}\b"
    assert re.search(needed, _section(bodies[1], "Dependencies"))
    # Items that depend on nothing claim no dependency.
    for body in (bodies[0], bodies[2]):
        section = _section(body, "Dependencies")
        assert not any(title in section for title in TITLES)
        assert not re.search(r"#\d", section)


@pytest.mark.parametrize(
    "contribution",
    ["", "Tidy things up.", "Tidy things up.\n\nAcceptance criteria:\n"],
    ids=["empty", "no-criteria-line", "empty-list"],
)
async def test_an_item_without_acceptance_criteria_is_not_filed(
    settings, store, checkpointer, contribution
) -> None:
    bare = {"title": "Polish everything", "contribution": contribution}
    runner = _runner(
        settings,
        store,
        checkpointer,
        RecordingPlanner(settings, _proposal(_item(0), bare)),
        PlanReviewer(settings),
    )
    run = await new_plan_run(store)

    pause = await _proceed(store, runner, run.id)
    if contribution:
        assert pause is not None and pause.kind is InterruptKind.PLAN_CONFIRM
        await _answer(store, runner, run.id, pause, PLAN_FILE)
    else:
        # An empty contribution is a malformed proposal: no prompt is raised.
        assert pause is None

    finished = await store.get_run(run.id)
    assert finished.status is RunStatus.FAILED
    assert "Polish everything" in (finished.error or "")
    assert "Polish everything" not in [link.title for link in finished.issue_links]
    # A refused proposal files nothing; otherwise only the bare item is held back.
    assert len(FakeIssueTracker.filed) == (1 if contribution else 0)


# ── regressions ─────────────────────────────────────────────────────────────


async def test_filing_runs_once_across_a_restart_and_a_redelivery(
    settings, store, checkpointer
) -> None:
    planner = RecordingPlanner(settings)
    implementation_reviewer = PlanReviewer(settings)
    first = _runner(settings, store, checkpointer, planner, implementation_reviewer)
    run = await new_plan_run(store)
    confirm = await _proceed(store, first, run.id)
    await store.answer_interrupt(run.id, confirm.id, PLAN_FILE)

    # A restarted backend picks the confirmed run up from its checkpoint.
    second = _runner(settings, store, checkpointer, planner, implementation_reviewer)
    claimed = await store.claim_next()
    assert claimed is not None
    await second.execute(claimed)
    assert len(FakeIssueTracker.filed) == 2

    # The same claim delivered again must not file again.
    third = _runner(settings, store, checkpointer, planner, implementation_reviewer)
    await third.execute(claimed)

    assert len(FakeIssueTracker.filed) == 2
    finished = await store.get_run(run.id)
    assert finished.status is RunStatus.SUCCEEDED
    assert len(finished.issue_links) == 2


async def test_one_question_per_interview_round_answered_to_the_planner(
    settings, store, checkpointer
) -> None:
    planner = RecordingPlanner(
        settings,
        {"status": "question", "question": "Who reads the report?"},
        {"status": "question", "question": "Which format do they need?"},
        _proposal(_item(0)),
    )
    implementation_reviewer = PlanReviewer(settings)
    runner = _runner(settings, store, checkpointer, planner, implementation_reviewer)
    run = await new_plan_run(store)

    first = await _proceed(store, runner, run.id)
    assert first.kind is InterruptKind.AGENT_QUESTION
    assert "Who reads the report?" in first.body
    assert "Which format" not in first.body
    assert len(planner.answers) == 1

    second = await _answer(store, runner, run.id, first, "The operators")
    assert second.kind is InterruptKind.AGENT_QUESTION
    assert "Which format do they need?" in second.body
    assert "Who reads" not in second.body
    assert len(planner.answers) == 2
    assert implementation_reviewer.corrections == [], "a question is not a proposal to judge"

    third = await _answer(store, runner, run.id, second, "Plain text")
    assert third.kind is InterruptKind.PLAN_CONFIRM
    assert planner.answers == [None, "The operators", "Plain text"]
