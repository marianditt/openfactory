"""Cockpit setup choices must reach every request without a restart.

The app wires a settings loader (``app.state.settings_loader``) that
resolves a fresh snapshot from the environment plus the database per
request. This is the path the real backend serves; the other API suites
mount a static snapshot, so this module pins the live contract: a setup
mutation is visible to the very next request, and no caller-visible
snapshot is mutated in place.
"""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI

from openfactory import setup
from openfactory.accounts import Accounts
from openfactory.api.routes import router
from openfactory.config import Settings
from openfactory.events import EventBus, EventRecorder
from openfactory.setup import effective_settings
from openfactory.store import Store


class _IdleWorker:
    def wake(self) -> None:
        return None


async def _live_stack(tmp_path: Path) -> tuple[FastAPI, Settings]:
    """An app wired the way the lifespan wires it: loader plus store."""

    def snapshot() -> Settings:
        return Settings(
            _env_file=None,
            state_dir=tmp_path / "state",
            db_path=tmp_path / "state" / "openfactory.db",
            testing=True,
            repo_default=None,
            github_token=None,
        )

    settings = snapshot()
    settings.ensure_dirs()
    store = Store(settings.db_path)
    await store.init()

    async def loader() -> Settings:
        return await effective_settings(snapshot(), store)

    app = FastAPI()
    app.include_router(router)
    app.state.settings = settings
    app.state.settings_loader = loader
    app.state.store = store
    app.state.accounts = Accounts(settings, store)
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = _IdleWorker()
    return app, settings


async def test_a_setup_change_serves_the_next_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, boot = await _live_stack(tmp_path)

    async def validate(repo: str, _token: str, _api_url: str) -> tuple[str, str]:
        return repo, "can push"

    monkeypatch.setattr(setup, "_validate_github", validate)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        before = (await client.get("/api/config")).json()
        assert before["repo_default"] is None
        body = {"connector": "github", "repo": "acme/widgets", "token": "ghp-token"}
        assert (await client.put("/api/setup/repository", json=body)).status_code == 200

        # No restart, and no mutation of the snapshot any caller already holds.
        after = (await client.get("/api/config")).json()
        assert after["repo_default"] == "acme/widgets"
        assert after["github_configured"] is True
        assert boot.repo_default is None
