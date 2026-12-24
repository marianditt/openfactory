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
from fastapi import FastAPI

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
            repo_connector="fixture",
            model_connector="opencode-zen",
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
    app.state.recorder = EventRecorder(store, EventBus())
    app.state.worker = _IdleWorker()
    return app, settings


async def test_a_connector_switch_serves_the_next_request(tmp_path: Path) -> None:
    app, boot = await _live_stack(tmp_path)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        before = (await client.get("/api/config")).json()
        assert before["model_connector"] == "opencode-zen"
        assert before["model"] == "claude-opus-5"

        switched = await client.put("/api/setup/connector", json={"connector": "opencode-go"})
        assert switched.status_code == 200
        assert switched.json()["runtime_connected"] is True

        # The next request serves the switched preset — no restart, and no
        # mutation of the snapshot any caller already holds.
        after = (await client.get("/api/config")).json()
        assert after["model_connector"] == "opencode-go"
        assert after["model"] == "glm-5.3"
        health = (await client.get("/api/health")).json()
        assert health["model_connector"] == "opencode-go"
        assert health["model"] == "glm-5.3"
        assert boot.model_connector == "opencode-zen"
