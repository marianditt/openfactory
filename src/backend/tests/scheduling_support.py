"""A real worker over the real graph, with agents a test can hold mid-step."""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from support import GATE_CHECKS, graph_runner, new_store, register_fakes

from openfactory.checks import CheckResult, GateOutcome
from openfactory.config import Settings
from openfactory.connectors.github import PullRequest
from openfactory.connectors.repos import register_repo_provider
from openfactory.db import connect
from openfactory.events import EventBus, EventRecorder
from openfactory.models import CheckSpec, RunCreate, RunStatus, RunWorkflow
from openfactory.readiness import RuntimeReadiness, always_ready
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeOrchestratorAgent,
    FakePlannerAgent,
    FakePlanReviewerAgent,
    FakeTesterAgent,
    FixtureRepoProvider,
)
from openfactory.worker import Worker

register_fakes()

# Recorded times far enough apart that no test's steps can close the gap.
AHEAD = 2000.0
BEHIND = 1000.0

# The agent rounds of one implement run that nobody interrupts.
SOLO_ROUNDS = ["orchestrator", "tester", "orchestrator", "implementer", "orchestrator"]


_UPDATES = {
    "computing_seconds": "UPDATE runs SET computing_seconds = ? WHERE id = ?",
    "created_at": "UPDATE runs SET created_at = ? WHERE id = ?",
    "repo": "UPDATE runs SET repo = ? WHERE id = ?",
    "scheduling_time": "UPDATE runs SET scheduling_time = ? WHERE id = ?",
    "status": "UPDATE runs SET status = ? WHERE id = ?",
}


async def set_fields(db_path: Path, run_id: str, **fields: object) -> None:
    """Write run columns directly, to arrange a scheduling situation."""
    async with connect(db_path) as conn:
        for name, value in fields.items():
            await conn.execute(_UPDATES[name], (value, run_id))
        await conn.commit()


async def eventually(predicate: Callable, what: str = "condition") -> None:
    """Wait until the predicate holds; fail with `what` when it never does."""
    try:
        await asyncio.wait_for(_polled(predicate), timeout=30)
    except TimeoutError:
        raise AssertionError(what) from None


async def _polled(predicate: Callable) -> None:
    while not await predicate():  # noqa: ASYNC110 - the store has no notification to wait for
        await asyncio.sleep(0.01)


class Hold:
    """One agent or gate round, stopped until the test releases it."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.released = asyncio.Event()

    async def reached(self) -> None:
        await asyncio.wait_for(self.entered.wait(), timeout=30)

    def release(self) -> None:
        self.released.set()


class Clock:
    """Computing time under a test's control: it stands still until `advance`."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds

    async def spend(self, seconds: float, held: Hold) -> None:
        """Let the held round take this long."""
        await held.reached()
        self.advance(seconds)
        held.release()


class Stage:
    """Records every round in order, and stops the ones a test asked to hold."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.calls: list[tuple[str, str]] = []
        self.running_counts: list[int] = []
        self.holds: dict[tuple[str, str], Hold] = {}
        self.every_hold: list[Hold] = []

    def hold(self, role: str, run_id: str) -> Hold:
        """Stop the next round of this role for this run."""
        held = self.holds[role, run_id] = Hold()
        self.every_hold.append(held)
        return held

    async def enter(self, role: str, run_id: str) -> None:
        self.calls.append((role, run_id))
        async with connect(self.db_path) as conn:
            cursor = await conn.execute("SELECT COUNT(*) AS n FROM runs WHERE status = 'running'")
            self.running_counts.append((await cursor.fetchone())["n"])
        held = self.holds.pop((role, run_id), None)
        if held is not None:
            held.entered.set()
            await held.released.wait()

    def rounds(self, run_id: str) -> list[str]:
        return [role for role, owner in self.calls if owner == run_id]

    def owners(self) -> list[str]:
        return [owner for _role, owner in self.calls]

    def release_all(self) -> None:
        for held in self.every_hold:
            held.release()


class _Directed:
    """Reports each send of a fake agent to the stage."""

    stage: Stage
    # Not `role`: the fake orchestrator overwrites an attribute of that name.
    staged_as: str

    async def send(self, **kwargs):
        result = await super().send(**kwargs)
        await self.stage.enter(self.staged_as, self.sent_runs[-1])
        return result


class _Implementer(_Directed, FakeAgent):
    staged_as = "implementer"


class _Orchestrator(_Directed, FakeOrchestratorAgent):
    staged_as = "orchestrator"


class _Tester(_Directed, FakeTesterAgent):
    staged_as = "tester"


class _PlanSide:
    """Reports a plan role's rounds under the plan run's id."""

    stage: Stage
    staged_as: str
    run_id = ""

    async def send(self, **kwargs):
        result = await super().send(**kwargs)
        await self.stage.enter(self.staged_as, self.run_id)
        return result


class _Planner(_PlanSide, FakePlannerAgent):
    staged_as = "planner"


class _PlanReviewer(_PlanSide, FakePlanReviewerAgent):
    staged_as = "plan_reviewer"


def publish_through(settings: Settings, stage: Stage) -> None:
    """Connect a repository that opens PR #9; `publish` can be held on the stage."""

    class PublishingProvider(FixtureRepoProvider):
        name = "scheduling-pr"
        supports_pull_requests = True

        async def publish(self, workspace, *, repo_ref, title, body):  # noqa: ARG002
            await stage.enter("publish", workspace.name)
            return PullRequest(number=9, url="https://example.test/pull/9", state="open")

    register_repo_provider("scheduling-pr", PublishingProvider)
    settings.repo_connector = "scheduling-pr"
    settings.pr_review = True


class Gate:
    """A check gate that fails chosen runs."""

    def __init__(self, stage: Stage) -> None:
        self.stage = stage
        self.failures: dict[str, int] = {}

    async def run(self, workspace, checks, **options) -> GateOutcome:  # noqa: ARG002
        run_id = options["run_id"]
        await self.stage.enter("gate", run_id)
        passed = self.failures.get(run_id, 0) == 0
        if not passed:
            self.failures[run_id] -= 1
        return GateOutcome(
            [CheckResult(c.name, c.command, "scripted", exit_code=int(not passed)) for c in checks]
        )


class Factory:
    """One backend process: a store, a graph runner, and its worker."""

    def __init__(self, settings: Settings, store: Store, stage: Stage) -> None:
        self.settings = settings
        self.store = store
        self.stage = stage
        self.gate = Gate(stage)
        self.worker: Worker | None = None
        self.started = False
        # The runs whose turn is not over yet, its last records included.
        self.executing: set[str] = set()

    def build(self, checkpointer, *, ask: bool) -> None:
        settings, stage = self.settings, self.stage
        self.implementer = _Implementer(settings, ask=ask)
        self.orchestrator, tester = _Orchestrator(settings), _Tester(settings)
        self.planner, self.plan_reviewer = _Planner(settings), _PlanReviewer(settings)
        for agent in (
            self.implementer, self.orchestrator, tester, self.planner, self.plan_reviewer
        ):
            agent.stage = stage
        runner = graph_runner(
            settings,
            self.store,
            checkpointer,
            self.implementer,
            orchestrator=self.orchestrator,
            tester=tester,
            planner=self.planner,
            plan_reviewer=self.plan_reviewer,
            **({"gate": self.gate} if GATE_CHECKS else {}),
        )
        self.runner = runner
        execute = runner.execute

        async def execute_noted(run) -> None:
            self.executing.add(run.id)
            try:
                await execute(run)
            finally:
                self.executing.remove(run.id)

        runner.execute = execute_noted
        readiness = RuntimeReadiness(settings, self.store, probe=always_ready(), settle_seconds=0)
        recorder = EventRecorder(self.store, EventBus())
        self.worker = Worker(self.store, recorder, runner, readiness)

    async def start(self) -> None:
        self.started = True
        await self.worker.start()
        self.worker.wake()

    async def stop(self) -> None:
        if self.started:
            self.started = False
            await asyncio.wait_for(self.worker.stop(), timeout=30)

    def wake(self) -> None:
        if self.started:
            self.worker.wake()

    async def submit(self, task: str = "Add a health check endpoint", **fields: object):
        run = await self.store.create_run(RunCreate(task=task))
        if fields:
            await set_fields(self.settings.db_path, run.id, **fields)
        self.wake()
        return run

    async def submit_plan(self):
        run = await self.store.create_run(
            RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
        )
        self.planner.run_id = self.plan_reviewer.run_id = run.id
        self.wake()
        return run

    async def answer(self, run_id: str, response: str) -> None:
        (pending,) = await self.store.list_interrupts(run_id)
        await self.store.answer_interrupt(run_id, pending.id, response)
        self.wake()

    async def run_of(self, run_id: str):
        return await self.store.get_run(run_id)

    async def reaches(self, status: RunStatus, *run_ids: str) -> None:
        """Wait until each run has the status and its turn is over."""
        for run_id in run_ids:

            async def arrived(run_id: str = run_id) -> bool:
                arrived = (await self.run_of(run_id)).status is status
                return arrived and run_id not in self.executing

            await eventually(arrived, f"{run_id} did not become {status}")

    async def event_types(self, run_id: str) -> list[str]:
        return [event.type for event in await self.store.list_events(run_id)]

    async def turns(self, run_id: str) -> list[str]:
        """The run's yield and continuation events, in order."""
        wanted = {"run.yielded", "run.continued"}
        return [kind for kind in await self.event_types(run_id) if kind in wanted]

    def phases(self, run_id: str) -> list[str]:
        steps = self.store.steps.every(run_id)
        return [step.phase for step in steps if step.phase != "human"]


@asynccontextmanager
async def factory(settings: Settings, stage: Stage | None = None, *, ask: bool = False):
    """A backend over the settings' databases; call `start` to run its worker."""
    store = await new_store(settings)
    built = Factory(settings, store, stage or Stage(settings.db_path))
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        built.build(checkpointer, ask=ask)
        try:
            yield built
        finally:
            built.stage.release_all()
            await built.stop()


def with_checks(settings: Settings, attempts: int) -> None:
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = attempts


async def held_with_rival(
    backend: Factory,
    *,
    role: str = "orchestrator",
    own_time: float = AHEAD,
    rival_time: float = BEHIND,
):
    """Run A held mid-step at `own_time`, and run B queued at `rival_time`."""
    first = await backend.submit("first", scheduling_time=own_time)
    held = backend.stage.hold(role, first.id)
    await backend.start()
    await held.reached()
    rival = await backend.submit("rival", scheduling_time=rival_time)
    return first, rival, held


async def yielded_to_rival(backend: Factory):
    """Run A yielded and queued; its rival B held in its first agent round."""
    first, rival, held = await held_with_rival(backend)
    rival_held = backend.stage.hold("orchestrator", rival.id)
    held.release()
    await rival_held.reached()
    return first, rival, rival_held
