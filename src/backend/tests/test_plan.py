"""The plan workflow: interview, confirm, file issues on the tracker."""

import re
from pathlib import Path

import httpx
import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.automation.plan import PLAN_CHOICES, PLAN_FILE, PLAN_REVISE
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.issues import register_issue_tracker
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import (
    InterruptKind,
    InterruptStatus,
    RunCreate,
    RunStatus,
    RunWorkflow,
)
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeIssueTracker,
    FakePlannerAgent,
    FakePlanReviewerAgent,
    FixtureRepoProvider,
)

REPO_ROOT = Path(__file__).resolve().parents[3]


register_repo_provider("fixture", FixtureRepoProvider)
register_issue_tracker("fake", FakeIssueTracker)


class ConventionalPlanner(FakePlannerAgent):
    """The fake planner, its items guaranteed to carry acceptance criteria."""

    async def send(self, *, request, emit):
        result = await super().send(request=request, emit=emit)
        if result.status == "done" and result.payload.proposal is not None:
            for item in result.payload.proposal.items:
                if "Acceptance criteria:" not in item.contribution:
                    item.contribution += (
                        f"\n\nAcceptance criteria:\n- {item.title} is covered by a test"
                    )
        return result


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        checkpoints_path=tmp_path / "checkpoints.db",
        workspaces_dir=tmp_path / "workspaces",
        mirrors_dir=tmp_path / "mirrors",
        fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
        repo_connector="fixture",
        issue_tracker="fake",
        testing=True,
    )


@pytest.fixture(autouse=True)
def _fresh_tracker():
    FakeIssueTracker.filed.clear()
    FakeIssueTracker.fail_titles.clear()
    FakeIssueTracker.warning_titles.clear()
    yield
    FakeIssueTracker.filed.clear()
    FakeIssueTracker.fail_titles.clear()
    FakeIssueTracker.warning_titles.clear()


def _pending(store: Store, run_id: str):
    return store.list_interrupts(run_id, InterruptStatus.PENDING)


async def _drive(runner: GraphRunner, store: Store, run_id: str, answers: list[str]):
    """Claim and execute the run, feeding each pending interrupt an answer.

    Returns the interrupts the run paused on, in order. The scripted answers
    are consumed one per pause; a pause with no answer left fails the test —
    an interactive workflow must never stall silently.
    """
    seen: list = []
    queue = list(answers)
    while True:
        claimed = await store.claim_next()
        assert claimed is not None, "the run is not queued to continue"
        await runner.execute(claimed)
        pending = await _pending(store, run_id)
        if not pending:
            return seen
        seen.append(pending[0])
        assert queue, f"the run paused on {pending[0].kind.value} with no scripted answer"
        await store.answer_interrupt(run_id, pending[0].id, queue.pop(0))


async def test_plan_run_interviews_then_files_issues(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        planner = ConventionalPlanner(settings)
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings),
            checkpointer,
            planner=planner,
            plan_reviewer=FakePlanReviewerAgent(settings),
        )

        run = await store.create_run(
            RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
        )
        assert run.workflow is RunWorkflow.PLAN
        seen = await _drive(
            runner, store, run.id, ["The demo area first", PLAN_FILE]
        )

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The interview question, then the confirm decision.
        assert [interrupt.kind for interrupt in seen] == [
            InterruptKind.AGENT_QUESTION,
            InterruptKind.PLAN_CONFIRM,
        ]
        # The agent-question interrupt carries the question as its body.
        assert seen[0].body and "repository area" in seen[0].body.lower()
        decision = seen[1].payload
        assert decision["choices"] == [PLAN_FILE, PLAN_REVISE]
        assert decision["destructive"] == []
        # The confirm question carries the proposed plan.
        assert "Goal: Reporting for the demo app" in seen[1].body
        assert "Plan:" in seen[1].body
        assert "1. Add the report module." in seen[1].body
        assert "Add the report module" in seen[1].body

        # The interview answers reached the planner's session, in order.
        assert planner.sent_answers == [None, "The demo area first"]

        # Two issues filed, once — one per plan step — with links back.
        assert len(FakeIssueTracker.filed) == 2
        first = FakeIssueTracker.filed[0]
        assert first["label"] == "Reporting for the demo app"
        # The body: the plan as the introduction, the contribution as the
        # scope section, and every other step fenced out.
        assert re.search(r"(?m)^## Plan\b", first["body"])
        assert "1. Add the report module." in first["body"]
        assert "2. Cover the report module with a test." in first["body"]
        assert re.search(r"(?m)^## Scope\b", first["body"])
        assert "describe()" in first["body"]
        assert "## Out of scope" in first["body"]
        assert "step 1 of the plan" in first["body"]
        second = FakeIssueTracker.filed[1]
        assert "step 2 of the plan" in second["body"]
        assert len(finished.issue_links) == 2
        # The human confirmed exactly what was filed, in the same order.
        assert [issue["title"] for issue in decision["issues"]] == [
            link.title for link in finished.issue_links
        ]
        assert [issue["body"] for issue in decision["issues"]] == [
            issue["body"] for issue in FakeIssueTracker.filed
        ]
        assert finished.issue_links[0].title == "Add the report module"
        assert finished.issue_links[0].label == "Reporting for the demo app"
        assert finished.issue_links[0].url
        assert finished.issue_links[0].number is not None
        assert finished.summary and "filed" in finished.summary.lower()

        # No implement-side artifacts exist for a plan run.
        assert finished.branch is None
        assert finished.pr_number is None

        events = await store.list_events(run.id)
        types = [event.type for event in events]
        assert "issue.created" in types
        assert "run.issues" in types
        assert "artifact.updated" not in types
        phases = {event.data.get("phase") for event in events if event.type == "phase.started"}
        assert {"prepare", "interview", "clarify", "confirm", "file", "done"} <= phases


async def test_plan_run_reports_label_warning_without_failing(settings: Settings) -> None:
    """A tracker that cannot apply a label still files the issue and says why."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    FakeIssueTracker.warning_titles.add("Add the report module")

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings),
            checkpointer,
            planner=ConventionalPlanner(settings),
            plan_reviewer=FakePlanReviewerAgent(settings),
        )
        run = await store.create_run(
            RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
        )
        await _drive(runner, store, run.id, ["The demo area first", PLAN_FILE])

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert len(finished.issue_links) == 2

        events = await store.list_events(run.id)
        warnings = [event for event in events if event.type == "issue.label_warning"]
        assert len(warnings) == 1
        assert "injected label warning" in (warnings[0].message or "")
        assert warnings[0].data["warning"]


async def test_plan_run_revision_loop_closes_only_on_confirmation(
    settings: Settings,
) -> None:
    """The human is not done refining: feedback re-enters the interview."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        planner = ConventionalPlanner(settings)
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings),
            checkpointer,
            planner=planner,
            plan_reviewer=FakePlanReviewerAgent(settings),
        )

        run = await store.create_run(
            RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
        )
        # Answer the question, refuse to file, give feedback, then confirm.
        seen = await _drive(
            runner,
            store,
            run.id,
            ["The demo area first", PLAN_REVISE, "Nothing, file as proposed", PLAN_FILE],
        )

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        assert [interrupt.kind for interrupt in seen] == [
            InterruptKind.AGENT_QUESTION,  # the planner's interview question
            InterruptKind.PLAN_CONFIRM,  # confirm the plan
            InterruptKind.AGENT_QUESTION,  # what should change?
            InterruptKind.PLAN_CONFIRM,  # the revised plan, confirmed
        ]
        # The revision feedback went back into the same session.
        assert planner.sent_answers == [
            None,
            "The demo area first",
            "The human reviewed the proposed plan and said: Nothing, file as proposed",
        ]
        # The confirmed plan was filed exactly once.
        assert len(FakeIssueTracker.filed) == 2
        assert len(finished.issue_links) == 2


async def test_implement_run_unchanged_by_the_plan_workflow(settings: Settings) -> None:
    """The default workflow stays the coding pipeline."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, FakeAgent(settings), checkpointer
        )
        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        assert run.workflow is RunWorkflow.IMPLEMENT

        seen = await _drive(runner, store, run.id, ["Yes, add a test"])

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.commit_sha
        # The implement workflow's agent question rides the role-tagged
        # clarify kind; the plan workflow above keeps agent_question.
        assert [interrupt.kind for interrupt in seen] == [InterruptKind.CLARIFY]
        assert FakeIssueTracker.filed == []
        assert finished.issue_links == []


async def test_partial_tracker_failure_keeps_the_filed_links(settings: Settings) -> None:
    """A rejected issue fails the run, but the human still sees what landed."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        # The planner proposes without interviewing, so the only pause is confirm.
        planner = ConventionalPlanner(settings, ask=False)
        runner = GraphRunner(
            settings,
            store,
            recorder,
            FakeAgent(settings),
            checkpointer,
            planner=planner,
            plan_reviewer=FakePlanReviewerAgent(settings),
        )
        run = await store.create_run(
            RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
        )
        FakeIssueTracker.fail_titles.add("Cover the report module with a test")

        seen = await _drive(runner, store, run.id, [PLAN_FILE])

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.FAILED
        assert [interrupt.kind for interrupt in seen] == [InterruptKind.PLAN_CONFIRM]
        assert "rejected 1 of 2" in (finished.error or "")
        assert "Cover the report module with a test" in (finished.error or "")

        # One issue landed before the failure, and its link survives it.
        assert len(FakeIssueTracker.filed) == 1
        assert [link.title for link in finished.issue_links] == ["Add the report module"]

        events = await store.list_events(run.id)
        types = [event.type for event in events]
        assert types.count("issue.created") == 1
        assert "run.issues" not in types


async def test_plan_confirm_refuses_prose(settings: Settings) -> None:
    """The respond API is the boundary for the plan confirm decision too.

    Prose can never be matched into filing: only the exact choices are
    accepted (ADR 0019), and the pending decision stays pending otherwise.
    """
    from fastapi import FastAPI

    from openfactory.api.routes import router

    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    class _IdleWorker:
        def wake(self) -> None:
            pass

    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = _IdleWorker()

    run = await store.create_run(
        RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
    )
    decision = await store.create_interrupt(
        run.id,
        InterruptKind.PLAN_CONFIRM,
        "Confirm the issue plan",
        body="The planner proposes 2 issue(s)…",
        payload={"choices": list(PLAN_CHOICES), "destructive": []},
    )

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Prose that reads as agreement is refused; filing is a decision.
        refused = await client.post(
            f"/api/runs/{run.id}/interrupts/{decision.id}/respond",
            json={"response": "yes, looks good, file everything"},
        )
        assert refused.status_code == 409
        assert "defined choices" in refused.json()["detail"]

        untouched = await store.get_interrupt(decision.id)
        assert untouched is not None
        assert untouched.status is InterruptStatus.PENDING

        # The exact choice is accepted.
        accepted = await client.post(
            f"/api/runs/{run.id}/interrupts/{decision.id}/respond",
            json={"response": PLAN_REVISE},
        )
        assert accepted.status_code == 200
        answered = await store.get_interrupt(decision.id)
        assert answered is not None
        assert answered.response == PLAN_REVISE


async def test_create_run_accepts_the_workflow(settings: Settings) -> None:
    """POST /api/runs carries the workflow; the default stays implement."""
    from fastapi import FastAPI

    from openfactory.api.routes import router

    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    class _IdleWorker:
        def wake(self) -> None:
            pass

    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = _IdleWorker()

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.post(
            "/api/runs",
            json={"task": "A reporting feature", "workflow": "plan"},
        )
        assert response.status_code == 201
        assert response.json()["workflow"] == "plan"
        assert response.json()["issue_links"] == []

        response = await client.post(
            "/api/runs",
            json={"task": "Add a health check endpoint"},
        )
        assert response.status_code == 201
        assert response.json()["workflow"] == "implement"
