"""Shared fixtures for the feature-divided suite.

The API-level suites (interrupts, runs, agent models, diagnostics) all wire a
FastAPI app the same way the real one does: settings, an initialized store,
an event recorder, and a worker stand-in that records wake-ups. The helpers
below read as the Gherkin they stand in for — a given app, a given store —
without any actual Gherkin.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from openfactory.config import Settings
from openfactory.store import Store

REPO_ROOT = Path(__file__).resolve().parents[3]

# Lets test modules `import support` whatever pytest's import mode is.
sys.path.insert(0, str(Path(__file__).resolve().parent))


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
def gate_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Gates run what a test puts into `support.GATE_CHECKS`, whatever the project holds."""
    from support import GATE_CHECKS

    GATE_CHECKS.clear()
    monkeypatch.setattr("openfactory.automation.graph.project_checks", lambda _root: [*GATE_CHECKS])


@pytest.fixture
def demo_settings(tmp_path: Path) -> Callable[..., Settings]:
    """Test-mode settings over the demo fixture repository, with overrides."""

    def build(**overrides: object) -> Settings:
        return Settings(
            _env_file=None,
            db_path=tmp_path / "openfactory.db",
            checkpoints_path=tmp_path / "checkpoints.db",
            workspaces_dir=tmp_path / "workspaces",
            mirrors_dir=tmp_path / "mirrors",
            fixture_repo=REPO_ROOT / "fixtures" / "demo-repo",
            testing=True,
            **overrides,
        )

    return build


@pytest.fixture
async def api_stack(tmp_path: Path) -> ApiStack:
    """Given a test-mode backend state: settings, a store, and the routes."""
    from support import new_store, wire_app

    settings = Settings(
        _env_file=None,
        db_path=tmp_path / "openfactory.db",
        workspaces_dir=tmp_path / "workspaces",
        agent_proxy_url="http://backend:3128",
        testing=True,
    )
    store = await new_store(settings)
    worker = IdleWorker()
    app = wire_app(settings, store, worker)
    return ApiStack(settings=settings, store=store, worker=worker, app=app)


@pytest.fixture
async def api_client(api_stack: ApiStack) -> httpx.AsyncClient:
    """A client that talks to the given app without crossing a socket."""
    from support import client_for

    async with client_for(api_stack.app) as client:
        yield client


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch):
    """Computing time passes only when the test calls `advance` or `spend`."""
    from scheduling_support import Clock

    stopped = Clock()
    monkeypatch.setattr("openfactory.scheduling.monotonic", stopped)
    return stopped


@pytest.fixture(autouse=True)
def _no_pacing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The fake agents pause between log lines for a watching human only."""
    monkeypatch.setattr("openfactory.testing.agents.PACE", 0)
