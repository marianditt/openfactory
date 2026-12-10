from pathlib import Path

import pytest

from openfactory.models import InterruptKind, InterruptStatus, RunCreate, RunStatus
from openfactory.store import Store


@pytest.fixture
async def store(tmp_path: Path) -> Store:
    store = Store(tmp_path / "openfactory.db")
    await store.init()
    return store


async def test_create_and_claim_run(store: Store) -> None:
    run = await store.create_run(RunCreate(task="Add a health check"))
    assert run.status is RunStatus.QUEUED

    claimed = await store.claim_next()
    assert claimed is not None
    assert claimed.id == run.id
    assert claimed.status is RunStatus.RUNNING
    # Nothing else to claim.
    assert await store.claim_next() is None


async def test_events_are_sequenced(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    first = await store.append_event(run.id, "log", message="one")
    second = await store.append_event(run.id, "log", message="two")
    assert first.seq == 1
    assert second.seq == 2

    events = await store.list_events(run.id)
    assert [event.message for event in events] == ["one", "two"]
    tail = await store.list_events(run.id, after_id=first.id)
    assert [event.message for event in tail] == ["two"]


async def test_interrupt_answer_requeues(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    claimed = await store.claim_next()
    assert claimed is not None
    await store.update_run(run.id, status=RunStatus.NEEDS_INPUT)

    interrupt = await store.create_interrupt(
        run.id, InterruptKind.AGENT_QUESTION, "Question?", body="Should I add tests?"
    )
    answered = await store.answer_interrupt(run.id, interrupt.id, "Yes, add tests")
    assert answered is not None
    assert answered.status is InterruptStatus.ANSWERED
    assert answered.response == "Yes, add tests"

    refreshed = await store.get_run(run.id)
    assert refreshed is not None
    assert refreshed.status is RunStatus.QUEUED
    assert refreshed.resume is True
    assert refreshed.resume_interrupt_id == interrupt.id

    with pytest.raises(ValueError):
        await store.answer_interrupt(run.id, interrupt.id, "again")


async def test_cancel_queued_run(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))
    cancelled = await store.request_cancel(run.id)
    assert cancelled is not None
    assert cancelled.status is RunStatus.CANCELLED
