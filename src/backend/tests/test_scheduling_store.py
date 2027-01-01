"""The queue's order, the late-joiner rule, and the upgrade, at the store."""

from pathlib import Path

import pytest
from scheduling_support import Clock, set_fields

from openfactory.db import connect
from openfactory.models import InterruptKind, RunCreate, RunStatus
from openfactory.store import Store


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "openfactory.db"


@pytest.fixture
async def store(db_path: Path) -> Store:
    store = Store(db_path)
    await store.init()
    return store


async def _run_with(store: Store, db_path: Path, **fields: object):
    run = await store.create_run(RunCreate(task="task"))
    await set_fields(db_path, run.id, **fields)
    return run


async def test_claims_follow_scheduling_time_then_age(store: Store, db_path: Path) -> None:
    runs = [
        await _run_with(store, db_path, scheduling_time=seconds)
        for seconds in (30.0, 10.0, 20.0, 10.0)
    ]
    # The last row inserted is the oldest run, so insertion order cannot pass for age.
    await set_fields(db_path, runs[3].id, created_at="2000-01-01T00:00:00+00:00")

    claimed = [await store.claim_next() for _ in runs]

    assert [run.id for run in claimed] == [runs[n].id for n in (3, 1, 2, 0)]
    assert {run.status for run in claimed} == {RunStatus.RUNNING}
    assert await store.claim_next() is None


async def test_the_first_run_starts_at_zero(store: Store) -> None:
    run = await store.create_run(RunCreate(task="task"))

    assert run.computing_seconds == 0.0
    assert run.scheduling_time == 0.0


async def test_a_new_run_joins_at_the_lowest_queued_time(store: Store, db_path: Path) -> None:
    # Runs that are finished or waiting for the human do not set the floor.
    await _run_with(store, db_path, scheduling_time=1.0, status="succeeded")
    await _run_with(store, db_path, scheduling_time=2.0, status="needs_input")
    await _run_with(store, db_path, scheduling_time=80.0)
    await _run_with(store, db_path, scheduling_time=50.0)

    joined = await store.create_run(RunCreate(task="late"))

    assert joined.scheduling_time == 50.0
    assert joined.computing_seconds == 0.0


async def test_a_new_run_counts_a_running_run(store: Store, db_path: Path) -> None:
    running = await store.create_run(RunCreate(task="running"))
    await store.claim_next()
    await set_fields(db_path, running.id, scheduling_time=70.0)

    joined = await store.create_run(RunCreate(task="late"))

    # No worker is timing a step here, so only the recorded time can count.
    assert joined.scheduling_time >= 70.0


async def test_a_run_that_gave_way_stops_counting(
    store: Store, db_path: Path, clock: Clock
) -> None:
    first = await store.create_run(RunCreate(task="first"))
    rival = await store.create_run(RunCreate(task="rival"))
    await store.claim_next()
    store.start_clock(first.id)
    clock.advance(30)
    assert await store.yield_run(first.id)
    await set_fields(db_path, rival.id, scheduling_time=500)

    clock.advance(1000)  # the first run is queued
    joined = await store.create_run(RunCreate(task="late"))

    assert joined.scheduling_time == 30


@pytest.mark.parametrize(("own", "expected"), [(5.0, 40.0), (40.0, 40.0), (90.0, 90.0)])
async def test_a_returning_run_is_raised_but_never_lowered(
    store: Store, db_path: Path, own: float, expected: float
) -> None:
    run = await store.create_run(RunCreate(task="asks"))
    await store.claim_next()
    await store.update_run(run.id, status=RunStatus.NEEDS_INPUT)
    interrupt = await store.create_interrupt(run.id, InterruptKind.AGENT_QUESTION, "Question?")
    await set_fields(db_path, run.id, scheduling_time=own, computing_seconds=7.0)
    await _run_with(store, db_path, scheduling_time=40.0)

    await store.answer_interrupt(run.id, interrupt.id, "Yes")

    returned = await store.get_run(run.id)
    assert returned.scheduling_time == expected
    assert returned.computing_seconds == 7.0


async def _database_from_before_scheduling(db_path: Path) -> None:
    columns = (
        "id TEXT PRIMARY KEY, status TEXT NOT NULL, task TEXT NOT NULL, repo TEXT, "
        "issue TEXT, branch TEXT, commit_sha TEXT, base_sha TEXT, plan TEXT, "
        "summary TEXT, error TEXT, pr_url TEXT, pr_number INTEGER, pr_state TEXT, "
        "merged_sha TEXT, awaiting_interrupt_id TEXT, resume INTEGER NOT NULL "
        "DEFAULT 0, resume_interrupt_id TEXT, created_at TEXT NOT NULL, "
        "updated_at TEXT NOT NULL, started_at TEXT, finished_at TEXT"
    )
    stamp = "2024-01-01T00:00:00+00:00"
    async with connect(db_path) as conn:
        await conn.execute(f"CREATE TABLE runs ({columns})")
        await conn.executemany(
            "INSERT INTO runs (id, status, task, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
            [
                ("run_done", "succeeded", "done before", stamp, stamp),
                ("run_waiting", "queued", "queued before", stamp, stamp),
            ],
        )
        await conn.commit()


async def test_an_existing_database_is_upgraded_in_place(db_path: Path) -> None:
    await _database_from_before_scheduling(db_path)
    store = Store(db_path)

    for _boot in range(2):
        await store.init()
        for run_id, task in (("run_done", "done before"), ("run_waiting", "queued before")):
            run = await store.get_run(run_id)
            assert run.task == task
            assert (run.computing_seconds, run.scheduling_time) == (0.0, 0.0)

    assert (await store.claim_next()).id == "run_waiting"
