"""In-process pub/sub for streaming a run to the cockpit over SSE."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass

from .activity import Activity, Kind
from .models import Event


@dataclass(frozen=True)
class StepChanged:
    """A step of the run has something new in its files; the files say what."""

    step: int
    # Only its activity grew.
    activity: bool


# None ends a stream that did not keep up: the browser connects again, and
# reads on from the last event it has seen.
Queue = asyncio.Queue[Event | StepChanged | None]


class EventBus:
    def __init__(self, waiting: int = 1000) -> None:
        self._subscribers: dict[str, set[Queue]] = defaultdict(set)
        self._waiting = waiting

    def publish(self, run_id: str, news: Event | StepChanged) -> None:
        for queue in list(self._subscribers.get(run_id, ())):
            if queue.qsize() < self._waiting:
                queue.put_nowait(news)
            else:
                # A run never waits for a browser, and never fails because of one.
                self._subscribers[run_id].discard(queue)
                queue.put_nowait(None)

    @asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[Queue]:
        queue: Queue = asyncio.Queue()
        self._subscribers[run_id].add(queue)
        try:
            yield queue
        finally:
            self._subscribers[run_id].discard(queue)
            if not self._subscribers[run_id]:
                self._subscribers.pop(run_id, None)


class EventRecorder:
    """Record what happens in a run and tell who watches it."""

    def __init__(self, store, bus: EventBus) -> None:  # type: ignore[no-untyped-def]
        self.store = store
        self.bus = bus
        store.steps.on_change = lambda run_id, step, activity: bus.publish(
            run_id, StepChanged(step, activity)
        )

    async def emit(self, run_id: str, type: str, **fields) -> Event:
        """Record what is about the run itself; ``fields`` are `Store.append_event`'s."""
        event = await self.store.append_event(run_id, type, **fields)
        self.bus.publish(run_id, event)
        return event

    async def note(self, run_id: str, kind: Kind, text: str = "", **facts) -> None:
        """Add to the activity of the step that is going on; ``facts`` are `Activity`'s."""
        self.store.steps.note(run_id, Activity(kind=kind, text=text, **facts))
