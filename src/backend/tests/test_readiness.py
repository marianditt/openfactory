"""The worker's readiness gate holds runs until the factory is activated."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openfactory.config import Settings
from openfactory.readiness import Readiness, RuntimeReadiness
from openfactory.store import Store


@pytest.fixture
async def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    return store


async def test_gate_waits_for_a_settle_window_and_resets_on_failure(store: Store) -> None:
    state = {"ready": True}

    async def probe() -> Readiness:
        return Readiness(True) if state["ready"] else Readiness(False, ("not activated",))

    settings = Settings(_env_file=None, testing=True)
    gate = RuntimeReadiness(settings, store, probe=probe, settle_seconds=0.05, cache_seconds=0)

    assert (await gate.check()).ready is False  # first healthy poll only starts the clock
    await asyncio.sleep(0.06)
    assert (await gate.check()).ready is True

    state["ready"] = False
    failed = await gate.check()
    assert failed.ready is False
    assert failed.reasons == ("not activated",)

    state["ready"] = True
    assert (await gate.check()).ready is False  # settle window starts over
    await asyncio.sleep(0.06)
    assert (await gate.check()).ready is True


async def test_a_broken_probe_blocks_runs_instead_of_crashing_the_worker(store: Store) -> None:
    async def probe() -> Readiness:
        raise RuntimeError("probe exploded")

    settings = Settings(_env_file=None, testing=True)
    gate = RuntimeReadiness(settings, store, probe=probe, settle_seconds=0)
    status = await gate.check()
    assert status.ready is False
    assert "readiness check failed" in status.message


async def test_gate_caches_a_recent_probe(store: Store) -> None:
    calls = 0

    async def probe() -> Readiness:
        nonlocal calls
        calls += 1
        return Readiness(True)

    settings = Settings(_env_file=None, testing=True)
    gate = RuntimeReadiness(settings, store, probe=probe, settle_seconds=0, cache_seconds=30)
    await gate.check()
    await gate.check()
    assert calls == 1


async def test_unactivated_factory_keeps_runs_blocked(store: Store) -> None:
    settings = Settings(_env_file=None, repo_default=None, github_token=None)
    gate = RuntimeReadiness(settings, store, settle_seconds=0)
    status = await gate.check()
    assert status.ready is False
    assert "not activated" in status.message
    assert "ai_account" in status.message


async def test_the_fixture_connector_passes_the_worker_gate(store: Store) -> None:
    """The documented test-factory boot lets the worker claim runs.

    ``OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture make
    dev-backend`` must activate without a repo name: the fixture provider
    ships its own template repository, so the readiness gate must let runs
    through instead of holding them queued forever.
    """
    settings = Settings(_env_file=None, testing=True, repo_connector="fixture")
    await store.set_login("opencode", "login")
    gate = RuntimeReadiness(settings, store, settle_seconds=0, cache_seconds=0)
    status = await gate.check()
    assert status.ready is True


async def test_activated_factory_is_ready(store: Store) -> None:
    settings = Settings(
        _env_file=None,
        repo_default="owner/repo",
        github_token="gh_test",
    )
    await store.set_login("opencode", "login")
    gate = RuntimeReadiness(settings, store, settle_seconds=0, cache_seconds=0)
    assert (await gate.check()).ready is True
