import asyncio
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.agents.base import AgentResult
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import (
    CheckSpec,
    InterruptStatus,
    RunCreate,
    RunStatus,
)
from openfactory.store import Store
from openfactory.testing import FakeAgent, FakeGate, FixtureRepoProvider

REPO_ROOT = Path(__file__).resolve().parents[2]


register_repo_provider("fixture", FixtureRepoProvider)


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
        testing=True,
    )


def _gate_events(events, phase: str) -> list:
    return [
        event
        for event in events
        if event.type == "phase.started" and event.data.get("phase") == phase
    ]


async def test_fake_run_pauses_then_completes(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    bus = EventBus()
    recorder = EventRecorder(store, bus)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, FakeAgent(settings), checkpointer)

        run = await store.create_run(RunCreate(task="Add a health check endpoint"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT

        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert len(pending) == 1
        assert pending[0].body
        assert pending[0].kind.value == "agent_question"

        await store.answer_interrupt(run.id, pending[0].id, "Yes, add a test")

        resumed = await store.claim_next()
        assert resumed is not None
        assert resumed.resume is True
        await runner.execute(resumed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED
        assert finished.commit_sha
        assert finished.summary

        workspace = settings.workspaces_dir / run.id
        diff, files = await FixtureRepoProvider(settings).diff(workspace)
        assert "factory_report.py" in diff
        assert "tests/test_factory_report.py" in files

        events = await store.list_events(run.id)
        types = [event.type for event in events]
        assert "phase.started" in types
        assert "interrupt.created" in types
        assert "artifact.updated" in types
        phases = {event.data.get("phase") for event in events if event.type == "phase.started"}
        assert {"intake", "clarify", "code", "checks", "commit", "verify", "done"} <= phases


async def test_checks_failure_feeds_report_back_into_the_session(
    settings: Settings,
) -> None:
    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add a lint-clean helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # The failing report went back through the same session as a fix round.
        reports = [report for report in agent.sent_reports if report]
        assert len(reports) == 1
        assert "fake failure #1" in reports[0]
        # Every code entry reattaches the same instance/session.
        assert agent.opened == [run.id, run.id]
        assert agent.closed == [run.id]

        events = await store.list_events(run.id)
        assert len(_gate_events(events, "checks")) == 2
        failed = [
            event
            for event in events
            if event.type == "phase.finished"
            and event.data.get("phase") == "checks"
            and event.data.get("passed") is False
        ]
        assert failed
        assert failed[0].data["failed"] == ["static"]


async def test_checks_verify_stage_fixes_before_push(settings: Settings) -> None:
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=1)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add a tested helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        finished = await store.get_run(run.id)
        assert finished is not None
        assert finished.status is RunStatus.SUCCEEDED

        # One failed verify round, one fix, then a passing verify before done.
        assert len(_gate_events(await store.list_events(run.id), "verify")) == 2
        reports = [report for report in agent.sent_reports if report]
        assert len(reports) == 1
        assert "fake failure #1" in reports[0]


async def test_checks_exhaustion_asks_the_human_then_fails(settings: Settings) -> None:
    settings.static_check_command = "make lint"
    settings.checks_attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add something unfixable"))
        claimed = await store.claim_next()
        assert claimed is not None

        # Initial failure + one authorized fix round (checks_attempts=1),
        # then the graph pauses for a human decision.
        await runner.execute(claimed)
        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        assert "Keep fixing" in pending[0].payload["choices"]
        assert "Fail the run" in pending[0].payload["choices"]
        # The destructive choice is marked in the payload; the cockpit styles
        # exactly these as danger buttons instead of guessing from the label.
        assert pending[0].payload["destructive"] == ["Fail the run"]
        assert "fake failure" in (pending[0].body or "")

        # The human gives the agent another batch of attempts.
        await store.answer_interrupt(run.id, pending[0].id, "Keep fixing")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        # Still failing after the fresh batch: ask again, then give up.
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]
        await store.answer_interrupt(run.id, pending[0].id, "Fail the run")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        failed_run = await store.get_run(run.id)
        assert failed_run is not None
        assert failed_run.status is RunStatus.FAILED
        assert "checks did not pass" in (failed_run.error or "")
        # The session is closed on the failure path, not left on disk.
        assert agent.closed == [run.id]


async def test_gate_pause_free_text_is_not_an_action(settings: Settings) -> None:
    """Only the defined 'Fail the run' choice fails a run — never prose.

    The old behavior matched 'abort'-style prefixes in free text to fail the
    run; free text is now reserved for agents, so an unrecognized answer takes
    the non-destructive branch and the human is asked again.
    """
    settings.static_check_command = "make lint"
    settings.checks_attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings, fail_times=99)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(
            settings, store, recorder, agent, checkpointer, gate=gate
        )
        run = await store.create_run(RunCreate(task="Add something unfixable"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        paused = await store.get_run(run.id)
        assert paused is not None
        assert paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]

        # Prose that used to read as "give up" must keep the run alive.
        await store.answer_interrupt(run.id, pending[0].id, "abort, this is hopeless")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        still_paused = await store.get_run(run.id)
        assert still_paused is not None
        assert still_paused.status is RunStatus.NEEDS_INPUT
        pending = await store.list_interrupts(run.id, InterruptStatus.PENDING)
        assert [item.kind.value for item in pending] == ["graph_decision"]

        # The exact choice is the only way to fail the run.
        await store.answer_interrupt(run.id, pending[0].id, "Fail the run")
        resumed = await store.claim_next()
        assert resumed is not None
        await runner.execute(resumed)

        failed_run = await store.get_run(run.id)
        assert failed_run is not None
        assert failed_run.status is RunStatus.FAILED
        assert "checks did not pass" in (failed_run.error or "")


async def test_failed_run_closes_the_session(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class ExplodingAgent(FakeAgent):
        async def send(self, *args, **kwargs):
            return AgentResult(status="error", error="the model exploded")

    agent = ExplodingAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Do something impossible"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

        failed_run = await store.get_run(run.id)
        assert failed_run is not None
        assert failed_run.status is RunStatus.FAILED
        # The runner closes the session when the graph raises.
        assert agent.closed == [run.id]


async def test_cancel_requested_before_execution_stops_at_the_guard(
    settings: Settings,
) -> None:
    """A run claimed with a pending cancel never reaches the agent."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Never start coding"))
        claimed = await store.claim_next()
        assert claimed is not None

        requested = await store.request_cancel(run.id)
        assert requested is not None
        assert requested.cancel_requested is True

        await runner.execute(claimed)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert cancelled.error == "cancelled by user"
        assert cancelled.cancel_requested is False
        # The guard stopped the run before any send, and the session was
        # still closed on the cancel path.
        assert agent.sent_reports == []
        assert agent.closed == [run.id]


async def test_cancel_interrupts_a_run_stuck_inside_a_node(settings: Settings) -> None:
    """The endless-loop case: a node that never returns must still be stoppable.

    The guard nodes only run between phases, so the runner races the graph
    against a cancellation watcher and interrupts it mid-node.
    """
    settings.cancel_poll_seconds = 0.05
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class StuckAgent(FakeAgent):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, ask=False)
            self.in_send = asyncio.Event()

        async def send(self, *args, **kwargs):
            self.in_send.set()
            await asyncio.sleep(3600)  # the endless loop

    agent = StuckAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Loop forever"))
        claimed = await store.claim_next()
        assert claimed is not None

        executing = asyncio.create_task(runner.execute(claimed))
        await asyncio.wait_for(agent.in_send.wait(), timeout=15)
        requested = await store.request_cancel(run.id)
        assert requested is not None
        assert requested.status is RunStatus.RUNNING

        await asyncio.wait_for(executing, timeout=15)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        assert cancelled.error == "cancelled by user"
        # The stuck send never finished, but the session was still closed.
        assert agent.closed == [run.id]
        messages = [event.message for event in await store.list_events(run.id)]
        assert "Cancellation requested; stopping the run." in messages


async def test_cancel_wins_over_a_pending_question(settings: Settings) -> None:
    """A cancel asked while the agent was mid-node must not leave a question open."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    recorder = EventRecorder(store, EventBus())

    class SlowQuestionAgent(FakeAgent):
        def __init__(self, settings: Settings) -> None:
            super().__init__(settings, ask=True)
            self.in_send = asyncio.Event()

        async def send(self, *args, **kwargs):
            self.in_send.set()
            await asyncio.sleep(0.2)
            return await super().send(*args, **kwargs)

    agent = SlowQuestionAgent(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer)
        run = await store.create_run(RunCreate(task="Ask me something first"))
        claimed = await store.claim_next()
        assert claimed is not None

        executing = asyncio.create_task(runner.execute(claimed))
        await asyncio.wait_for(agent.in_send.wait(), timeout=15)
        await store.request_cancel(run.id)

        await asyncio.wait_for(executing, timeout=15)

        cancelled = await store.get_run(run.id)
        assert cancelled is not None
        assert cancelled.status is RunStatus.CANCELLED
        # The graph reached its question, but the run is cancelled instead of
        # parked in needs_input with a pending interrupt.
        assert await store.list_interrupts(run.id, InterruptStatus.PENDING) == []
        assert agent.closed == [run.id]
