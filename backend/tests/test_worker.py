"""Worker startup recovery and its process-level diagnostics."""

from __future__ import annotations

import asyncio
from pathlib import Path

from openfactory.events import EventBus, EventRecorder
from openfactory.models import RunCreate, RunStatus
from openfactory.store import Store
from openfactory.worker import Worker


class _FailingRunner:
    async def execute(self, run) -> None:
        raise RuntimeError("runner exploded")


async def _wait_for(predicate) -> None:
    for _ in range(200):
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

    worker = Worker(store, EventRecorder(store, EventBus()), _FailingRunner())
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


async def _status(store: Store, run_id: str):
    run = await store.get_run(run_id)
    return run.status if run else None
