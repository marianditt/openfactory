"""Shared fixtures for the feature-divided suite.

The API-level suites (interrupts, runs, agent models, diagnostics) all wire a
FastAPI app the same way the real one does: settings, an initialized store,
an event recorder, and a worker stand-in that records wake-ups. The helpers
below read as the Gherkin they stand in for — a given app, a given store —
without any actual Gherkin.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from openfactory.accounts import Accounts
from openfactory.api.routes import router
from openfactory.config import Settings
from openfactory.events import EventBus, EventRecorder
from openfactory.store import Store


@dataclass
class IdleWorker:
    """A worker stand-in that stays idle but records every wake-up."""

    woke: bool = False

    def wake(self) -> None:
        self.woke = True


@dataclass
class ApiStack:
    """A FastAPI app wired the way the backend wires it, for ASGI tests."""

    settings: Settings
    store: Store
    worker: IdleWorker
    app: FastAPI


@pytest.fixture
async def api_stack(tmp_path: Path) -> ApiStack:
    """Given a test-mode backend state: settings, a store, and the routes."""
    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        agent_proxy_url="http://backend:3128",
        testing=True,
    )
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    worker = IdleWorker()
    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.store = store
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = worker
    app.state.accounts = Accounts(settings, store)
    return ApiStack(settings=settings, store=store, worker=worker, app=app)


@pytest.fixture
async def api_client(api_stack: ApiStack) -> httpx.AsyncClient:
    """A client that talks to the given app without crossing a socket."""
    transport = httpx.ASGITransport(app=api_stack.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake agents pause between log lines for a watching human only."""
    monkeypatch.setattr("openfactory.testing.agents.PACE", 0)
