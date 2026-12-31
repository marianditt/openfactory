"""Plain helpers shared by test modules; `conftest.py` makes them importable."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from openfactory.accounts import Accounts
from openfactory.api.routes import router
from openfactory.automation.runner import GraphRunner
from openfactory.config import Settings
from openfactory.connectors.issues import register_issue_tracker
from openfactory.connectors.repos import register_repo_provider
from openfactory.events import EventBus, EventRecorder
from openfactory.models import CheckSpec, InterruptStatus, RunCreate, RunStatus, RunWorkflow
from openfactory.store import Store
from openfactory.testing import FakeAgent, FakeIssueTracker, FixtureRepoProvider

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
