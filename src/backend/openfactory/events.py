"""In-process pub/sub for streaming run events over SSE."""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .activity import Activity, Kind
from .models import Event


class EventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[Event]]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def publish(self, event: Event) -> None:
        async with self._lock:
            queues = list(self._subscribers.get(event.run_id, ()))
        for queue in queues:
            queue.put_nowait(event)

    @asynccontextmanager
    async def subscribe(self, run_id: str) -> AsyncIterator[asyncio.Queue[Event]]:
        queue: asyncio.Queue[Event] = asyncio.Queue(maxsize=1000)
        async with self._lock:
            self._subscribers[run_id].add(queue)
        try:
            yield queue
        finally:
            async with self._lock:
                self._subscribers[run_id].discard(queue)
                if not self._subscribers[run_id]:
                    self._subscribers.pop(run_id, None)


class EventRecorder:
    """Append an event and fan it out in one call."""

    def __init__(self, store, bus: EventBus) -> None:  # type: ignore[no-untyped-def]
        self.store = store
        self.bus = bus

    async def emit(self, run_id: str, type: str, **fields) -> Event:
        """``fields`` are `Store.append_event`'s: message, level, data."""
        event = await self.store.append_event(run_id, type, **fields)
        await self.bus.publish(event)
        return event

    async def note(self, run_id: str, kind: Kind, text: str = "", **facts) -> None:
        """Add to the activity of the step that is going on; ``facts`` are `Activity`'s."""
        self.store.steps.note(run_id, Activity(kind=kind, text=text, **facts))
