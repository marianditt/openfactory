"""Every step of a run has a numbered folder that says how it went."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from support import graph_runner, new_plan_run, new_store, pending_interrupts, register_fakes

from openfactory.agents.base import AgentFailure, AgentSend
from openfactory.automation.nodes import send_round
from openfactory.config import Settings
from openfactory.messages import InvalidMessage
from openfactory.models import ModelChoice, RunCreate, RunStatus
from openfactory.steps import StepFolders
from openfactory.testing import (
    FakeAgent,
    FakeImplementationReviewerAgent,
    FakeOrchestratorAgent,
    FakePlannerAgent,
    FakePlanReviewerAgent,
    FakeTesterAgent,
)
from openfactory.testing.agents import approval, plan_rejection

MODEL = ModelChoice(account="claude-code", model="opus")

register_fakes()


def records(settings: Settings, run_id: str) -> dict[str, dict]:
    """Each step's folder name with its record, in order."""
    folders = sorted((settings.db_path.parent / "runs" / run_id).iterdir())
    return {
        folder.name: json.loads((folder / "step.json").read_text(encoding="utf-8"))
        for folder in folders
    }


@pytest.fixture
def settings(demo_settings) -> Settings:
    settings = demo_settings(pr_review=False, repo_connector="fixture", issue_tracker="fake")
    settings.ensure_dirs()
    return settings


@pytest.fixture
async def drive(settings: Settings):
    """A store, and a function that builds a runner with the given roles."""
    store = await new_store(settings)
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:

        def runner(**roles):
            fakes = {
                "implementer": FakeAgent(settings, ask=False),
                "orchestrator": FakeOrchestratorAgent(settings),
                "tester": FakeTesterAgent(settings),
                "implementation_reviewer": FakeImplementationReviewerAgent(settings),
                "planner": FakePlannerAgent(settings, ask=False),
                "plan_reviewer": FakePlanReviewerAgent(settings),
            }
            return graph_runner(settings, store, checkpointer, **{**fakes, **roles})

        yield store, runner


async def _turn(store, runner) -> None:
    claimed = await store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)


async def test_every_step_is_numbered_in_order(settings: Settings, drive) -> None:
    store, runner = drive
    run = await store.create_run(RunCreate(task="Add a report"))
    await _turn(store, runner())

    steps = records(settings, run.id)
    phases = [record["phase"] for record in steps.values()]
    assert list(steps) == [f"{number:04d}-{phase}" for number, phase in enumerate(phases, 1)]
    assert phases[:5] == ["prepare", "orchestrator", "tester", "orchestrator", "implementer"]
    assert phases[-1] == "done"
    assert {record["status"] for record in steps.values()} == {"done"}
    assert all(record["started_at"] <= record["ended_at"] for record in steps.values())
    # Nothing of it is in the project's copy, where it could be committed.
    assert not list((settings.workspaces_dir / run.id).rglob("step.json"))


async def test_a_waiting_step_keeps_its_number(settings: Settings, drive) -> None:
    store, runner = drive
    plan = runner()
    run = await new_plan_run(store)
    await _turn(store, plan)

    name, waiting = list(records(settings, run.id).items())[-1]
    assert name.endswith("-confirm")
    assert (waiting["status"], waiting["ended_at"], waiting["attempts"]) == ("waiting", None, [])

    (question,) = await pending_interrupts(store, run.id)
    await store.answer_interrupt(run.id, question.id, "File the issues")
    await _turn(store, plan)

    steps = records(settings, run.id)
    assert steps[name]["status"] == "done"
    assert steps[name]["started_at"] == waiting["started_at"]
    phases = [record["phase"] for record in steps.values()]
    assert phases == ["prepare", "interview", "plan_reviewer", "confirm", "file", "done"]


async def test_a_blocked_round_is_repeated_as_a_new_step(settings: Settings, drive) -> None:
    class Blocked(FakePlannerAgent):
        waited = False

        async def send(self, *, request, emit):
            if self.waited:
                return await super().send(request=request, emit=emit)
            self.waited = True
            return AgentFailure(status="blocked", agent="planner", error="Out of allowance.")

    store, runner = drive
    plan = runner(planner=Blocked(settings, ask=False))
    run = await new_plan_run(store)
    await _turn(store, plan)
    (question,) = await pending_interrupts(store, run.id)
    await store.answer_interrupt(run.id, question.id, "Continue")
    await _turn(store, plan)

    steps = [(name, record["status"]) for name, record in records(settings, run.id).items()]
    assert steps[1:4] == [("0002-interview", "failed"), ("0003-ask", "done"), ("0004-interview", "done")]


async def test_a_failed_run_ends_in_a_failed_step(settings: Settings, drive) -> None:
    class Broken(FakePlannerAgent):
        async def send(self, *, request, emit):  # noqa: ARG002
            store.steps.begin_attempt(request.run_id, MODEL)
            raise RuntimeError("no answer")

    store, runner = drive
    run = await new_plan_run(store)
    await _turn(store, runner(planner=Broken(settings)))

    assert (await store.get_run(run.id)).status is RunStatus.FAILED
    steps = records(settings, run.id)
    assert [record["status"] for record in steps.values()] == ["done", "failed"]
    (attempt,) = steps["0002-interview"]["attempts"]
    assert attempt["outcome"] == "interrupted"
    assert attempt["ended_at"] is not None


@pytest.mark.parametrize("answer", [None, "Cancel"])
async def test_a_cancelled_run_leaves_no_open_step(settings: Settings, drive, answer) -> None:
    """Cancelled from outside, or as the answer to a waiting step."""
    store, runner = drive
    reviewer = FakePlanReviewerAgent(settings, script=[plan_rejection("Not yet")] * 9)
    settings.attempts = 1
    plan = runner(plan_reviewer=reviewer)
    run = await new_plan_run(store)
    await _turn(store, plan)
    (question,) = await pending_interrupts(store, run.id)
    if answer is None:
        await store.request_cancel(run.id)
    else:
        await store.answer_interrupt(run.id, question.id, answer)
        await _turn(store, plan)

    assert (await store.get_run(run.id)).status is RunStatus.CANCELLED
    statuses = [record["status"] for record in records(settings, run.id).values()]
    assert statuses == [*["done"] * (len(statuses) - 1), "cancelled"]


async def test_a_restart_closes_the_step_it_interrupted(settings: Settings) -> None:
    store = await new_store(settings)
    run = await store.create_run(RunCreate(task="Add a report"))
    await store.claim_next()
    store.steps.begin(run.id, "prepare")
    store.steps.begin_attempt(run.id, MODEL)

    assert await (await new_store(settings)).fail_stale_running() == 1

    (record,) = records(settings, run.id).values()
    assert record["status"] == "failed"
    assert [attempt["outcome"] for attempt in record["attempts"]] == ["interrupted"]


async def test_an_invalid_message_is_an_attempt_of_its_own(settings: Settings) -> None:
    """Also when the agent's tool accepted it and only the run's state speaks against it."""
    store = await new_store(settings)
    store.steps.begin("run_1", "plan_reviewer")

    class Reviewer(FakePlanReviewerAgent):
        async def send(self, *, request, emit):
            store.steps.begin_attempt(request.run_id, MODEL)
            result = await super().send(request=request, emit=emit)
            store.steps.end_attempt(request.run_id, "ok")
            return result

    def judge(message) -> None:
        if message.status == "ok":
            raise InvalidMessage(["status: not now"])

    async def emit(*args) -> None:
        pass

    reviewer = Reviewer(settings, script=[approval(), plan_rejection("Too vague")])
    request = AgentSend(task="Plan", workspace=settings.workspaces_dir, run_id="run_1")
    result = await send_round(
        reviewer, emit, steps=store.steps, request=request, judge=judge
    )

    assert result.status == "failed"
    assert reviewer.sent_corrections == [None, "status: not now"]
    attempts = records(settings, "run_1")["0001-plan_reviewer"]["attempts"]
    assert [attempt["outcome"] for attempt in attempts] == ["invalid_result", "ok"]


async def test_messages_lie_in_the_step_that_wrote_them(settings: Settings, drive) -> None:
    """One file each; who was given it only names it."""
    store, runner = drive
    reviewer = FakePlanReviewerAgent(settings, script=[plan_rejection("Too vague")])
    run = await new_plan_run(store)
    await _turn(store, runner(plan_reviewer=reviewer))

    received = {name: record["received"] for name, record in records(settings, run.id).items()}
    assert received == {
        "0001-prepare": [],
        "0002-interview": [],
        "0003-plan_reviewer": ["0002-interview/out/plan.json"],
        "0004-interview": ["0003-plan_reviewer/out/result.json"],
        "0005-plan_reviewer": ["0004-interview/out/plan.json"],
        "0006-confirm": [],
    }
    root = settings.db_path.parent / "runs" / run.id
    written = {str(file.relative_to(root)) for file in root.glob("*/*/*")}
    assert written == {file for files in received.values() for file in files} | {
        "0005-plan_reviewer/out/result.json"
    }


def test_numbers_go_on_past_a_folder_without_a_record(tmp_path: Path) -> None:
    steps = StepFolders(tmp_path)
    steps.begin("run_1", "prepare")
    steps.end("run_1", "done")
    (tmp_path / "run_1" / "0002-tester").mkdir()
    steps.begin("run_1", "tester")
    steps.end("run_1", "done")
    steps.begin("run_1", "commit")
    assert sorted(path.name for path in (tmp_path / "run_1").iterdir()) == [
        "0001-prepare",
        "0002-tester",
        "0003-commit",
    ]
