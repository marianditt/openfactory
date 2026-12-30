"""Background worker: claims queued runs and executes them one at a time.

A claimed run may yield at a step boundary and return to the queue (ADR 0042).
"""

from __future__ import annotations

import asyncio
import logging

from .automation.runner import GraphRunner
from .diagnostics import record
from .events import EventRecorder
from .models import RunStatus
from .readiness import RuntimeReadiness
from .store import Store

logger = logging.getLogger(__name__)


class Worker:
    def __init__(
        self,
        store: Store,
        recorder: EventRecorder,
        runner: GraphRunner,
        readiness: RuntimeReadiness,
    ) -> None:
        self.store = store
        self.recorder = recorder
        self.runner = runner
        self.readiness = readiness
        self._wake = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._blocked = False

    def wake(self) -> None:
        self._wake.set()

    async def start(self) -> None:
        stale, run_ids = await self.store.fail_stale_running_detailed()
        if stale:
            logger.warning("marked %s stale running run(s) as failed", stale)
            await record(
                self.store,
                "runs.stale_recovered",
                level="warning",
                message=f"marked {stale} stale running run(s) as failed",
                data={"count": stale, "run_ids": run_ids},
            )
        self._task = asyncio.create_task(self._loop(), name="openfactory-worker")

    async def stop(self) -> None:
        self._stopping = True
        self._wake.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        while not self._stopping:
            # Keep queued runs queued while the factory is not usable yet. A
            # wake-up re-probes immediately; otherwise the poll below retries
            # once a second.
            status = await self.readiness.check()
            if not status.ready:
                await self._note_blocked(status)
                await self._wait_for_wake()
                continue
            await self._note_recovered()

            run = await self.store.claim_next()
            if run is None:
                await self._wait_for_wake()
                continue
            await self._execute(run)

    async def _wait_for_wake(self) -> None:
        """Sleep until woken, at most one second."""
        self._wake.clear()
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=1.0)
        except TimeoutError:
            pass

    async def _note_blocked(self, status) -> None:
        if self._blocked:
            return
        self._blocked = True
        logger.warning("worker waiting for runtime readiness: %s", status.message)
        await record(
            self.store,
            "worker.readiness_blocked",
            level="warning",
            source="worker",
            message=status.message,
            data={"reasons": list(status.reasons)},
        )

    async def _note_recovered(self) -> None:
        if not self._blocked:
            return
        self._blocked = False
        await record(
            self.store,
            "worker.readiness_recovered",
            source="worker",
            message="runtime services are ready; claiming queued runs",
        )

    async def _execute(self, run) -> None:
        await self.recorder.emit(
            run.id,
            "run.status",
            message="running",
            data={"status": RunStatus.RUNNING.value, "run_id": run.id},
        )
        try:
            await self.runner.execute(run)
        except Exception as exc:
            logger.exception("unhandled error executing run %s", run.id)
            await self._fail(run.id, exc)

    async def _fail(self, run_id: str, exc: Exception) -> None:
        await record(
            self.store,
            "run.execution_exception",
            level="error",
            source="worker",
            message=str(exc) or exc.__class__.__name__,
            run_id=run_id,
            data={"exception": exc.__class__.__name__},
        )
        updated = await self.store.finish_run(
            run_id, RunStatus.FAILED, error=str(exc) or exc.__class__.__name__
        )
        await self.recorder.emit(run_id, "error", message=str(exc), level="error")
        if updated:
            await self.recorder.emit(
                run_id,
                "run.status",
                message=updated.status.value,
                data={"status": updated.status.value},
            )
