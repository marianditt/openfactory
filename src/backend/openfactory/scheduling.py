"""Which run goes next: computing time and scheduling time (ADR 0042).

The SQL helpers run on the caller's connection, under the store's write lock.
"""

from __future__ import annotations

from time import monotonic

import aiosqlite

from .models import RunStatus


class StepClocks:
    """The computing time of executing runs that is not yet persisted."""

    def __init__(self) -> None:
        self._started: dict[str, float] = {}

    def start(self, run_id: str) -> None:
        self._started[run_id] = monotonic()

    def elapsed(self, run_id: str) -> float:
        started = self._started.get(run_id)
        return 0.0 if started is None else monotonic() - started

    def lap(self, run_id: str) -> float:
        """Take the elapsed time of a running clock, which keeps running."""
        seconds = self.elapsed(run_id)
        if run_id in self._started:
            self.start(run_id)
        return seconds

    def stop(self, run_id: str) -> float:
        seconds = self.elapsed(run_id)
        self._started.pop(run_id, None)
        return seconds


async def charge(conn: aiosqlite.Connection, run_id: str, seconds: float) -> None:
    """Add executed time to both of a run's times."""
    await conn.execute(
        "UPDATE runs SET computing_seconds = computing_seconds + ?, "
        "scheduling_time = scheduling_time + ? WHERE id = ?",
        (seconds, seconds, run_id),
    )


async def catch_up(conn: aiosqlite.Connection, run_id: str, clocks: StepClocks) -> float:
    """The late-joiner rule, for a run about to enter the queue.

    Raises its scheduling time to the lowest one among the other queued or
    running runs, never lowering it. Returns that floor, 0 without other runs.
    """
    cursor = await conn.execute(
        "SELECT id, scheduling_time FROM runs WHERE status IN (?, ?) AND id != ?",
        (RunStatus.QUEUED.value, RunStatus.RUNNING.value, run_id),
    )
    floor = min(
        (row["scheduling_time"] + clocks.elapsed(row["id"]) for row in await cursor.fetchall()),
        default=0.0,
    )
    await conn.execute(
        "UPDATE runs SET scheduling_time = MAX(scheduling_time, ?) WHERE id = ?",
        (floor, run_id),
    )
    return floor
