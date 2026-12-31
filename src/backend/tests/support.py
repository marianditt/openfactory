"""Plain helpers shared by test modules; `conftest.py` makes them importable."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from openfactory.accounts import Accounts
from openfactory.api.routes import router
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.issues import register_issue_tracker
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import CheckSpec, InterruptStatus, RunCreate, RunStatus, RunWorkflow
from openfactory.store import Store
from openfactory.testing import (
    FakeAgent,
    FakeGate,
    FakeIssueTracker,
    FakeOrchestratorAgent,
    FakeTesterAgent,
    FixtureRepoProvider,
)

# What the gates find to run in a workspace, where the `gate_checks` fixture is used.
GATE_CHECKS: list[CheckSpec] = []


def register_fakes() -> None:
    """Register the fixture repository and the fake issue tracker."""
    register_repo_provider("fixture", FixtureRepoProvider)
    register_issue_tracker("fake", FakeIssueTracker)


def graph_runner(
    settings: Settings, store: Store, checkpointer, implementer=None, **roles
) -> GraphRunner:
    """A runner with the given roles; the implementer defaults to the fake agent."""
    recorder = EventRecorder(store, EventBus())
    implementer = implementer or FakeAgent(settings)
    return GraphRunner(settings, store, recorder, checkpointer, implementer, **roles)


async def new_plan_run(store: Store):
    return await store.create_run(
        RunCreate(task="A reporting feature", workflow=RunWorkflow.PLAN)
    )


async def pending_interrupts(store: Store, run_id: str) -> list:
    return await store.list_interrupts(run_id, InterruptStatus.PENDING)


async def new_store(settings: Settings) -> Store:
    """An initialized store over the settings' database."""
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()
    return store


async def status_of(store: Store, run_id: str, status: RunStatus):
    """The run, checked to be in the given status."""
    run = await store.get_run(run_id)
    assert run is not None
    assert run.status is status
    return run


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

    async def run(self, workspace: Path, checks, **options):
        stage = checks[0].stage if checks else "precommit"
        self.order.append(f"gate:{stage}")
        saved, self.fail_times = self.fail_times, self.fail_stages.get(
            stage, self.fail_times
        )
        try:
            return await super().run(workspace, checks, **options)
        finally:
            self.fail_times = saved


@asynccontextmanager
async def _graph(settings: Settings, store: Store, agent, **roles):
    """A runner over the settings' checkpoint database."""
    async with AsyncSqliteSaver.from_conn_string(str(settings.checkpoints_db)) as checkpointer:
        recorder = EventRecorder(store, EventBus())
        yield GraphRunner(settings, store, recorder, checkpointer, agent, **roles)


async def _execute_next(store: Store, runner: GraphRunner):
    """Claim the queued run and execute it; return the claim."""
    claimed = await store.claim_next()
    assert claimed is not None
    await runner.execute(claimed)
    return claimed


def run_helpers(default_task: str):
    """`_start`, `_started`, and `_paused`, with a test module's own default task."""

    async def _start(store: Store, runner: GraphRunner, task: str = default_task):
        run = await store.create_run(RunCreate(task=task))
        await _execute_next(store, runner)
        return run

    @asynccontextmanager
    async def _started(settings: Settings, agent, task: str = default_task, **roles):
        """A new store and runner with one run already executed once."""
        store = await new_store(settings)
        async with _graph(settings, store, agent, **roles) as runner:
            yield store, runner, await _start(store, runner, task)

    @asynccontextmanager
    async def _paused(settings: Settings, agent, task: str = default_task, **roles):
        """`_started`, with the run waiting for the human."""
        async with _started(settings, agent, task, **roles) as (store, runner, run):
            await status_of(store, run.id, RunStatus.NEEDS_INPUT)
            yield store, runner, run

    return _start, _started, _paused


def _relay_roles(settings: Settings):
    """The default orchestrator, tester, and implementer, none of them asking."""
    orchestrator = FakeOrchestratorAgent(settings)
    tester = FakeTesterAgent(settings)
    return orchestrator, tester, FakeAgent(settings, ask=False)


async def _pending(store: Store, run_id: str) -> list:
    return await pending_interrupts(store, run_id)


async def _escalation(store: Store, run_id: str, origin: str | None = None):
    """The one pending escalation, optionally of a given origin."""
    pending = await _pending(store, run_id)
    assert [item.kind.value for item in pending] == ["escalation"]
    if origin is not None:
        assert pending[0].payload["origin"] == origin
    return pending[0]


async def _answer(store: Store, runner: GraphRunner, run_id: str, choice: str) -> RunStatus:
    pending = await _pending(store, run_id)
    await store.answer_interrupt(run_id, pending[0].id, choice)
    await _execute_next(store, runner)
    run = await store.get_run(run_id)
    assert run is not None
    return run.status


async def _cancel(store: Store, runner: GraphRunner, run_id: str):
    """Answer the pending decision with Cancel and check the run ended so."""
    await _answer(store, runner, run_id, "Cancel")
    return await status_of(store, run_id, RunStatus.CANCELLED)


async def _resume_verification(store: Store, runner: GraphRunner, run_id: str) -> None:
    await store.requeue_for_verification(run_id)
    assert (await _execute_next(store, runner)).resume_verify is True


async def _state(runner: GraphRunner, run_id: str) -> dict:
    snapshot = await runner.graph.aget_state({"configurable": {"thread_id": run_id}})
    return snapshot.values or {}


def wire_app(settings: Settings, store: Store, worker: object = None) -> FastAPI:
    """The API routes wired the way the backend wires them."""
    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = worker
    app.state.accounts = Accounts(settings, store)
    return app


@asynccontextmanager
async def client_for(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    """A client that talks to the app without crossing a socket."""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
