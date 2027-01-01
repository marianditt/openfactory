"""Worker startup recovery and its process-level diagnostics."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from openfactory.config import Settings
from openfactory.events import EventBus, EventRecorder
from openfactory.models import RunCreate, RunStatus
from openfactory.readiness import Readiness, RuntimeReadiness, always_ready
from openfactory.store import Store
from openfactory.worker import Worker


class _FailingRunner:
    async def execute(self, run) -> None:  # noqa: ARG002
        raise RuntimeError("runner exploded")


async def _wait_for(predicate) -> None:
    for _ in range(1000):
        if await predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition was not met")


async def test_worker_records_stale_recovery_and_execution_exception(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    stale_run = await store.create_run(RunCreate(task="left running"))
    await store.claim_next()  # simulate a run in flight when the process died
    failing_run = await store.create_run(RunCreate(task="will blow up"))

    async def failing_run_is_finished() -> bool:
        return await _status(store, failing_run.id) is RunStatus.FAILED

    settings = Settings(_env_file=None, db_path=tmp_path / "openfactory.db", testing=True)
    readiness = RuntimeReadiness(settings, store, probe=always_ready(), settle_seconds=0)
    worker = Worker(store, EventRecorder(store, EventBus()), _FailingRunner(), readiness)
    await worker.start()
    try:
        await _wait_for(failing_run_is_finished)
    finally:
        await worker.stop()

    stale = await store.list_system_events(kind="runs.stale_recovered")
    assert len(stale) == 1
    assert stale[0].level == "warning"
    assert stale[0].data == {"count": 1, "run_ids": [stale_run.id]}
    assert await _status(store, stale_run.id) is RunStatus.FAILED

    errors = await store.list_system_events(kind="run.execution_exception")
    assert len(errors) == 1
    assert errors[0].level == "error"
    assert errors[0].run_id == failing_run.id
    assert errors[0].data == {"exception": "RuntimeError"}


@pytest.mark.parametrize("woken", [True, False], ids=["woken", "looks-by-itself"])
async def test_worker_holds_queued_runs_until_services_are_ready(
    tmp_path: Path, woken: bool
) -> None:
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    run = await store.create_run(RunCreate(task="wait for the gateway"))

    state = {"ready": False}

    async def probe() -> Readiness:
        if state["ready"]:
            return Readiness(True)
        return Readiness(False, ("model gateway is unreachable (ConnectError)",))

    settings = Settings(_env_file=None, db_path=tmp_path / "openfactory.db", testing=True)
    readiness = RuntimeReadiness(settings, store, probe=probe, settle_seconds=0, cache_seconds=0)

    class _RecordingRunner:
        def __init__(self) -> None:
            self.calls = 0

        async def execute(self, run) -> None:
            self.calls += 1
            await store.finish_run(run.id, RunStatus.SUCCEEDED)

    runner = _RecordingRunner()
    worker = Worker(store, EventRecorder(store, EventBus()), runner, readiness)
    await worker.start()
    try:
        await _wait_for(
            lambda: _has_diagnostic(store, "worker.readiness_blocked")
        )
        assert runner.calls == 0
        assert await _status(store, run.id) is RunStatus.QUEUED

        async def run_succeeded() -> bool:
            return await _status(store, run.id) is RunStatus.SUCCEEDED

        state["ready"] = True
        if woken:
            worker.wake()
        await _wait_for(run_succeeded)
    finally:
        await worker.stop()

    assert runner.calls == 1
    blocked = await store.list_system_events(kind="worker.readiness_blocked")
    assert blocked[0].level == "warning"
    assert blocked[0].data["reasons"] == ["model gateway is unreachable (ConnectError)"]
    assert len(await store.list_system_events(kind="worker.readiness_recovered")) == 1


async def _has_diagnostic(store: Store, kind: str) -> bool:
    return bool(await store.list_system_events(kind=kind))


async def _status(store: Store, run_id: str):
    run = await store.get_run(run_id)
    return run.status if run else None
