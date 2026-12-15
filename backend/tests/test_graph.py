import asyncio
import subprocess
from pathlib import Path

import pytest
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.agents.base import AgentResult
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.repos import (
    GitError,
    RebaseResult,
    register_repo_provider,
)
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


def _git(*args: str, cwd: Path) -> str:
    """Real git in a workspace, the way a landed upstream move would run it."""
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.test", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _step(step):
    """A scripted rebase step: a plain result, or a callable workspace → result."""
    return step if callable(step) else (lambda workspace: step)


class ScriptedRebaseProvider(FixtureRepoProvider):
    """A fixture provider whose gate rebases are scripted and recorded.

    `rebases` / `continues` are consumed one per call — each entry is a
    `RebaseResult` or a callable receiving the workspace (which may raise, to
    model a failed fetch, or run real git, to model a landed move). An
    exhausted script answers like any provider without an upstream. Every
    call is recorded into `order`, which the gate shares, so tests can assert
    the fetch/rebase/resolution/check ordering.
    """

    name = "scripted"

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.rebases: list = []
        self.continues: list = []
        self.order: list[str] = []
        self.saw: dict[str, str] = {}

    async def rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        self.order.append("rebase")
        if not self.rebases:
            return await super().rebase(workspace, repo_ref)
        return _step(self.rebases.pop(0))(workspace)

    async def continue_rebase(self, workspace: Path, repo_ref: str | None) -> RebaseResult:
        self.order.append("continue")
        if not self.continues:
            return await super().continue_rebase(workspace, repo_ref)
        return _step(self.continues.pop(0))(workspace)


class RecordingGate(FakeGate):
    """The deterministic gate, recording every run into the provider's order.

    `fail_stages` scopes the failing rounds to one stage (the FakeGate's own
    `fail_times` bound applies to every stage, which would also fail rounds a
    test did not ask for).
    """

    def __init__(
        self,
        settings: Settings,
        order: list[str],
        *,
        fail_times: int = 0,
        fail_stages: dict[str, int] | None = None,
    ) -> None:
        super().__init__(settings, fail_times=fail_times)
        self.order = order
        self.fail_stages = fail_stages or {}

    async def run(self, workspace: Path, checks, *, run_id: str, emit, setup_command: str = ""):
        stage = checks[0].stage if checks else "precommit"
        self.order.append(f"gate:{stage}")
        saved, self.fail_times = self.fail_times, self.fail_stages.get(
            stage, self.fail_times
        )
        try:
            return await super().run(
                workspace,
                checks,
                run_id=run_id,
                emit=emit,
                setup_command=setup_command,
            )
        finally:
            self.fail_times = saved


def _scripted(settings: Settings) -> ScriptedRebaseProvider:
    """One scripted provider instance wired in as the run's repo connector."""
    provider = ScriptedRebaseProvider(settings)
    register_repo_provider("scripted", lambda _settings: provider)
    settings.repo_connector = "scripted"
    return provider


async def _drive(settings: Settings, store: Store, agent, gate) -> str:
    """Run one task through the graph to a terminal state; return the run id."""
    recorder = EventRecorder(store, EventBus())
    async with AsyncSqliteSaver.from_conn_string(
        str(settings.checkpoints_db)
    ) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Add a scripted helper"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)
        return run.id


def _conflict_step(workspace: Path) -> RebaseResult:
    """A stopped rebase: both sides of the conflict sit in the workspace files."""
    (workspace / "README.md").write_text(
        "The demo repository.\n"
        "<<<<<<< HEAD\n"
        "The agent's line.\n"
        "=======\n"
        "The upstream line.\n"
        ">>>>>>> origin/main\n",
        encoding="utf-8",
    )
    return RebaseResult(
        status="conflict",
        base_branch="main",
        conflicts=["README.md"],
        output="the rebase onto origin/main stopped with conflicts; resolve the marked files",
    )


_UNRESOLVED = RebaseResult(
    status="conflict",
    base_branch="main",
    conflicts=["README.md"],
    output="these files still carry a whole conflict hunk; finish the resolution",
)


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
        assert {"intake", "clarify", "code", "rebase", "checks", "commit", "test", "done"} <= phases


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


async def test_checks_test_stage_fixes_before_push(settings: Settings) -> None:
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

        # One failed test round, one fix, then a passing test before done.
        assert len(_gate_events(await store.list_events(run.id), "test")) == 2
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


# ── the gate's rebase onto the latest selected base ─────────────────────────


async def test_empty_gate_stage_skips_rebase_and_checks(settings: Settings) -> None:
    """A stage with no configured checks is skipped without running git/gate work."""

    settings.static_check_command = None
    settings.checks = []
    settings.checks_auto = False
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    # No checks configured => no rebase, no gate execution.
    assert provider.order == []


async def test_gate_completes_a_rebase_before_every_check_round(
    settings: Settings,
) -> None:
    """Fetch/rebase first, checks second — every round, both stages.

    The gate refreshes the base before `GateRunner.run` on every non-empty
    entry: the first precommit round, its fix round, the first prepush
    round, and — because a fix after `test` re-enters through `checks` —
    that fix's precommit round and the prepush retry. No check ever runs
    while a move is unfinished.
    """
    settings.static_check_command = "make lint"
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(
        settings, provider.order, fail_stages={"precommit": 1, "prepush": 1}
    )

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    # The fixture provider has no upstream, so every move is a no-op — but the
    # ordering is the contract: a rebase precedes every gate round, fix rounds
    # included, at both stages.
    assert provider.order == [
        "rebase",
        "gate:precommit",  # fails; the report goes back into the session
        "rebase",
        "gate:precommit",  # the fix round, moved onto the fresh tip first
        "rebase",
        "gate:prepush",  # fails; the fix after test re-enters via checks
        "rebase",
        "gate:precommit",  # the post-test fix round moves first too
        "rebase",
        "gate:prepush",  # the retry judges the rewritten commit
    ]
    # No conflict round happened: nothing was sent as a conflict report.
    assert [report for report in agent.sent_conflicts if report] == []


async def test_rebase_conflict_in_a_fix_round_resolves_before_checks(
    settings: Settings,
) -> None:
    """A conflict is resolved by the persistent session, then checks run.

    The move onto the latest base stops with conflicts inside the fix round;
    the same implementer session gets the conflict report, resolves the marked
    files by editing them, and the continued rebase must land before the
    checks judge anything. No human is asked anything on the way.
    """
    settings.static_check_command = "make lint"
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    # Round 1 moves cleanly and the checks fail; the fix round's move stops
    # with a conflict; the push round moves cleanly again.
    provider.rebases = [
        RebaseResult(status="noop"),
        _conflict_step,
        RebaseResult(status="noop"),
    ]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order, fail_stages={"precommit": 1})

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == [
        "rebase",
        "gate:precommit",
        "rebase",
        "continue",
        "gate:precommit",
        "rebase",
        "gate:prepush",
    ]
    # The conflict went through the same persistent session, exactly once.
    conflicts = [report for report in agent.sent_conflicts if report]
    assert len(conflicts) == 1
    assert conflicts[0].conflicts == ["README.md"]
    assert conflicts[0].base_branch == "main"
    # The session was reattached for the conflict round, on top of the two
    # code rounds (initial + fix).
    assert agent.opened == [run_id, run_id, run_id]
    # The marked file was resolved in place: markers gone, both sides kept.
    readme = (settings.workspaces_dir / run_id / "README.md").read_text(encoding="utf-8")
    assert "<<<<<<<" not in readme
    assert "The agent's line." in readme
    assert "The upstream line." in readme
    # Conflicts produce no human interrupt — the run simply finished.
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    messages = [event.message or "" for event in await store.list_events(run_id)]
    assert any("stopped with 1 conflict(s)" in message for message in messages)
    assert any("conflicts were resolved" in message for message in messages)


async def test_test_stage_rebase_conflict_resolves_before_push(
    settings: Settings,
) -> None:
    """The prepush gate resolves its own conflicts before the final checks."""
    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    # The precommit gate is empty, so the run's first move happens at test.
    provider.rebases = [_conflict_step]
    provider.continues = [RebaseResult(status="complete", base_branch="main")]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert provider.order == ["rebase", "continue", "gate:prepush"]
    conflicts = [report for report in agent.sent_conflicts if report]
    assert len(conflicts) == 1
    assert conflicts[0].conflicts == ["README.md"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []


async def test_unresolved_rebase_conflicts_fail_the_run(
    settings: Settings,
) -> None:
    """A rebase the implementer cannot land fails the run — no pause, no checks.

    The conflict bound is `checks_attempts` sends per rebase. With one attempt
    spent and the move still conflicted, the run fails with the latest
    report; no check ever ran against the half-moved workspace and no human
    was interrupted.
    """
    settings.static_check_command = "make lint"
    settings.checks_attempts = 1
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]
    provider.continues = [_UNRESOLVED]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    failed = await store.get_run(run_id)
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert "could not be completed within 1 conflict-resolution attempt" in (
        failed.error or ""
    )
    assert "whole conflict hunk" in (failed.error or "")
    # Exactly one bounded send; the checks never ran; nothing was asked.
    conflicts = [report for report in agent.sent_conflicts if report]
    assert len(conflicts) == 1
    assert provider.order == ["rebase", "continue"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed == [run_id]


async def test_rebase_conflict_agent_question_fails_the_run(
    settings: Settings,
) -> None:
    """A question during a conflict round is terminal, never a clarify pause."""
    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_conflict_step]

    class QuestioningAgent(FakeAgent):
        async def send(self, *args, **kwargs):
            if kwargs.get("conflict_report"):
                return AgentResult(
                    status="question", question="Which side should win?"
                )
            return await super().send(*args, **kwargs)

    agent = QuestioningAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    failed = await store.get_run(run_id)
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert "asked a question" in (failed.error or "")
    assert "autonomous" in (failed.error or "")
    assert "Which side should win?" in (failed.error or "")
    assert provider.order == ["rebase"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed == [run_id]


async def test_rebase_failure_fails_the_run(settings: Settings) -> None:
    """A move that cannot even start (fetch, missing base) fails clearly."""

    def _failing(workspace: Path) -> RebaseResult:
        raise GitError("the base branch 'gone' does not exist on the upstream mirror")

    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_failing]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    failed = await store.get_run(run_id)
    assert failed is not None
    assert failed.status is RunStatus.FAILED
    assert "the base branch 'gone' does not exist" in (failed.error or "")
    assert provider.order == ["rebase"]
    assert await store.list_interrupts(run_id, InterruptStatus.PENDING) == []
    assert agent.closed == [run_id]


async def test_checks_stage_rebase_move_is_reflected_in_the_diff(
    settings: Settings,
) -> None:
    """A base that moves between rounds shows up in the stored/API diff.

    The upstream lands before the precommit checks judge the work; the
    rebased run diffs from the moved base, so the upstream file is part of
    the base — not part of the run's change.
    """

    def _upstream_lands(workspace: Path) -> RebaseResult:
        (workspace / "upstream.txt").write_text("upstream change\n", encoding="utf-8")
        _git("add", "upstream.txt", cwd=workspace)
        _git("commit", "--quiet", "-m", "Upstream change", cwd=workspace)
        tip = _git("rev-parse", "HEAD", cwd=workspace)
        return RebaseResult(
            status="complete", base_branch="main", base_sha=tip, head_sha=tip
        )

    settings.static_check_command = "make lint"
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_upstream_lands]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert finished.base_sha is not None

    events = await store.list_events(run_id)
    intake = [
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "intake"
    ][0]
    old_base = intake.data["base_sha"]
    assert finished.base_sha != old_base
    messages = [event.message or "" for event in events]
    assert any("The base moved to" in message for message in messages)

    workspace = settings.workspaces_dir / run_id
    # The API diff is computed from the stored base: the upstream file is now
    # part of the base, so only the agent's change remains the run's diff.
    diff, files = await FixtureRepoProvider(settings).diff(workspace, finished.base_sha)
    assert "src/demo/factory_report.py" in files
    assert "upstream.txt" not in files
    assert "factory_report" in diff
    # Against the base the run started from, the same head would have carried
    # the upstream change as part of the run — the move is what moved it out.
    _, old_files = await FixtureRepoProvider(settings).diff(workspace, old_base)
    assert "upstream.txt" in old_files

    artifacts = [event for event in events if event.type == "artifact.updated"]
    assert artifacts
    assert "src/demo/factory_report.py" in artifacts[0].data["files"]
    assert "upstream.txt" not in artifacts[0].data["files"]


async def test_test_rebase_rewrite_refreshes_the_commit(
    settings: Settings,
) -> None:
    """A prepush move cannot leave a stale commit SHA in the run's record.

    The upstream lands and the run commit is replayed onto it — a new head.
    The gate must record the rewritten commit and recompute the committed
    diff metadata against the moved base before the run finishes.
    """

    def _upstream_replay(workspace: Path) -> RebaseResult:
        base = _git("rev-parse", "HEAD~1", cwd=workspace)
        _git("checkout", "--quiet", "-b", "of-upstream", base, cwd=workspace)
        (workspace / "upstream.txt").write_text("upstream change\n", encoding="utf-8")
        _git("add", "upstream.txt", cwd=workspace)
        _git("commit", "--quiet", "-m", "Upstream change", cwd=workspace)
        tip = _git("rev-parse", "HEAD", cwd=workspace)
        _git("checkout", "--quiet", "main", cwd=workspace)
        _git("rebase", "--quiet", "--onto", "of-upstream", base, cwd=workspace)
        head = _git("rev-parse", "HEAD", cwd=workspace)
        provider.saw = {"base": tip, "head": head}
        return RebaseResult(
            status="complete", base_branch="main", base_sha=tip, head_sha=head
        )

    settings.checks = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    provider = _scripted(settings)
    provider.rebases = [_upstream_replay]
    agent = FakeAgent(settings, ask=False)
    gate = RecordingGate(settings, provider.order)

    run_id = await _drive(settings, store, agent, gate)

    finished = await store.get_run(run_id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    events = await store.list_events(run_id)
    committed = [
        event
        for event in events
        if event.type == "phase.finished" and event.data.get("phase") == "commit"
    ][0]
    stale = committed.data["commit_sha"]

    # The recorded commit follows the rewritten head, and the base follows
    # the upstream tip the run was moved onto.
    assert finished.commit_sha == provider.saw["head"]
    assert finished.commit_sha != stale
    assert finished.base_sha == provider.saw["base"]
    messages = [event.message or "" for event in events]
    assert any("rewrote the run commit" in message for message in messages)

    # The committed diff metadata was recomputed against the moved base: the
    # upstream file is part of the base, not part of the run.
    workspace = settings.workspaces_dir / run_id
    _, files = await FixtureRepoProvider(settings).diff(
        workspace, finished.base_sha
    )
    assert "src/demo/factory_report.py" in files
    assert "upstream.txt" not in files
    artifacts = [event for event in events if event.type == "artifact.updated"]
    assert artifacts
    assert artifacts[0].data["commit_sha"] == provider.saw["head"]
    assert "upstream.txt" not in artifacts[0].data["files"]
    assert "src/demo/factory_report.py" in artifacts[0].data["files"]


async def test_repo_checks_setup_command_reaches_the_gate(settings: Settings) -> None:
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    await store.replace_repo_checks(
        "owner/repo",
        [CheckSpec(name="lint", command="echo check").model_dump()],
        setup_command="echo install",
    )
    recorder = EventRecorder(store, EventBus())
    agent = FakeAgent(settings, ask=False)
    gate = FakeGate(settings)

    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        runner = GraphRunner(settings, store, recorder, agent, checkpointer, gate=gate)
        run = await store.create_run(RunCreate(task="Add a helper", repo="owner/repo"))
        claimed = await store.claim_next()
        assert claimed is not None
        await runner.execute(claimed)

    finished = await store.get_run(run.id)
    assert finished is not None
    assert finished.status is RunStatus.SUCCEEDED
    assert gate.calls
    assert gate.last_setup_command == "echo install"
