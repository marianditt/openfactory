"""How a run is streamed to whoever watches it."""

from openfactory.events import EventBus, EventRecorder, StepChanged
from openfactory.models import RunCreate


async def test_a_watcher_hears_of_events_and_of_steps(api_stack) -> None:
    store, bus = api_stack.store, EventBus()
    recorder = EventRecorder(store, bus)
    run = await store.create_run(RunCreate(task="x"))
    async with bus.subscribe(run.id) as queue:
        store.steps.begin(run.id, "prepare")
        await recorder.note(run.id, "action", "Cloning")
        event = await recorder.emit(run.id, "run.status", message="running")
        store.steps.end(run.id, "done")

        assert [queue.get_nowait() for _ in range(queue.qsize())] == [
            StepChanged(1, activity=False),
            StepChanged(1, activity=True),
            event,
            StepChanged(1, activity=False),
        ]


async def test_a_watcher_that_does_not_keep_up_never_stops_the_run() -> None:
    bus = EventBus(waiting=2)
    async with bus.subscribe("run_1") as slow:
        for _ in range(5):
            bus.publish("run_1", StepChanged(1, activity=True))
        async with bus.subscribe("run_1") as other:
            bus.publish("run_1", StepChanged(2, activity=True))
            assert other.get_nowait() == StepChanged(2, activity=True)
        heard = [slow.get_nowait() for _ in range(slow.qsize())]
    # Its stream ends, and the browser connects again.
    assert heard == [StepChanged(1, activity=True)] * 2 + [None]
