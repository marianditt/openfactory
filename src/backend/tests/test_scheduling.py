"""Runs take turns at graph step boundaries, least computing time first."""

import asyncio
import time

import pytest
from scheduling_support import (
    AHEAD,
    BEHIND,
    FAR,
    SOLO_ROUNDS,
    Stage,
    factory,
    held_with_rival,
    publish_through,
    set_fields,
    with_checks,
    yielded_to_rival,
)

from openfactory.config import Settings
from openfactory.messages import as_text
from openfactory.models import InterruptStatus, RunStatus


@pytest.fixture
def settings(demo_settings, gate_checks) -> Settings:  # noqa: ARG001 - patches what the gates find
    built = demo_settings(repo_connector="fixture", issue_tracker="fake")
    # Cancellation is then honored at step boundaries, not by the mid-step watcher.
    built.cancel_poll_seconds = 3600
    return built


async def test_only_one_run_is_ever_running(settings: Settings) -> None:
    async with factory(settings) as backend:
        runs = [await backend.submit(f"task {n}") for n in range(3)]
        await backend.start()
        await backend.reaches(RunStatus.SUCCEEDED, *(run.id for run in runs))

        assert set(backend.stage.running_counts) == {1}
        # The runs really were interleaved, not executed one after another.
        owners = backend.stage.owners()
        first_rounds = [at for at, owner in enumerate(owners) if owner == runs[0].id]
        assert first_rounds[-1] - first_rounds[0] >= len(first_rounds)


async def test_a_plan_run_starts_after_the_step_in_progress(settings: Settings) -> None:
    async with factory(settings) as backend:
        coding = await backend.submit(scheduling_time=AHEAD)
        coding_held = backend.stage.hold("implementer", coding.id)
        await backend.start()
        await coding_held.reached()

        plan = await backend.submit_plan()
        plan_held = backend.stage.hold("planner", plan.id)
        await set_fields(settings.db_path, plan.id, scheduling_time=BEHIND)
        assert (await backend.run_of(plan.id)).status is RunStatus.QUEUED
        coding_held.release()
        await plan_held.reached()

        # The implement run neither paused nor finished, nor took another step.
        assert (await backend.run_of(coding.id)).status is RunStatus.QUEUED
        assert backend.stage.rounds(coding.id) == SOLO_ROUNDS[:4]


async def test_a_plan_run_yields_and_continues(settings: Settings) -> None:
    async with factory(settings) as backend:
        plan = await backend.submit_plan()
        coding = await backend.submit()
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, plan.id)
        await backend.reaches(RunStatus.SUCCEEDED, coding.id)

        assert (await backend.turns(plan.id))[:2] == ["run.yielded", "run.continued"]
        assert backend.stage.rounds(plan.id) == ["planner"]
        assert (await backend.phases(plan.id)).count("prepare") == 1


async def test_an_equal_scheduling_time_does_not_yield(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, rival, held = await held_with_rival(backend, own_time=FAR, rival_time=FAR)
        held.release()
        await backend.reaches(RunStatus.SUCCEEDED, first.id, rival.id)

        assert "run.yielded" not in await backend.event_types(first.id)
        assert backend.stage.owners()[: len(SOLO_ROUNDS)] == [first.id] * len(SOLO_ROUNDS)


async def test_a_strictly_lower_scheduling_time_yields(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, rival, held = await held_with_rival(backend, rival_time=BEHIND)
        held.release()
        await backend.reaches(RunStatus.SUCCEEDED, first.id, rival.id)

        owners = backend.stage.owners()
        assert owners == [first.id] + [rival.id] * 5 + [first.id] * 4


async def test_each_yield_and_continuation_is_a_status_event(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, rival, held = await held_with_rival(backend)
        held.release()
        await backend.reaches(RunStatus.SUCCEEDED, first.id, rival.id)

        turns = await backend.turns(first.id)
        assert turns.count("run.yielded") == 1
        assert "run.continued" in turns[turns.index("run.yielded") :]
        assert "run.yielded" not in await backend.turns(rival.id)


async def test_computing_time_counts_agent_rounds_and_checks(settings: Settings) -> None:
    with_checks(settings, attempts=3)
    async with factory(settings) as backend:
        backend.gate.seconds = 1.0
        run = await backend.submit()
        held = backend.stage.hold("implementer", run.id)
        await backend.start()
        await held.reached()
        await asyncio.sleep(1.0)
        held.release()
        await backend.reaches(RunStatus.SUCCEEDED, run.id)

        finished = await backend.run_of(run.id)
        assert finished.computing_seconds >= 1.9
        assert finished.scheduling_time >= 1.9


async def test_queued_and_waiting_time_is_not_computing_time(settings: Settings) -> None:
    async with factory(settings, ask=True) as backend:
        run = await backend.submit()
        await asyncio.sleep(1.0)  # queued
        started = time.monotonic()
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, run.id)
        executing = time.monotonic() - started
        paused = (await backend.run_of(run.id)).computing_seconds

        await asyncio.sleep(1.0)  # waiting for the human
        assert (await backend.run_of(run.id)).computing_seconds == paused
        resumed = time.monotonic()
        await backend.answer(run.id, "Yes, add a test")
        await backend.reaches(RunStatus.SUCCEEDED, run.id)
        executing += time.monotonic() - resumed

        total = (await backend.run_of(run.id)).computing_seconds
        assert 0 < paused < total <= executing


async def test_computing_time_survives_a_restart(settings: Settings) -> None:
    async with factory(settings, ask=True) as backend:
        run = await backend.submit()
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, run.id)
        before = (await backend.run_of(run.id)).computing_seconds
    assert before > 0

    async with factory(settings, ask=True) as restarted:
        assert (await restarted.run_of(run.id)).computing_seconds == before
        held = restarted.stage.hold("implementer", run.id)
        await restarted.answer(run.id, "Yes, add a test")
        await restarted.start()
        await held.reached()
        await asyncio.sleep(0.3)
        held.release()
        await restarted.reaches(RunStatus.SUCCEEDED, run.id)

        assert (await restarted.run_of(run.id)).computing_seconds >= before + 0.3


async def test_a_late_joiner_counts_the_step_in_progress(settings: Settings) -> None:
    async with factory(settings) as backend:
        first = await backend.submit()
        held = backend.stage.hold("orchestrator", first.id)
        await backend.start()
        await held.reached()
        await asyncio.sleep(0.5)  # the step in progress costs at least this much

        late = await backend.submit("late")
        assert (await backend.run_of(late.id)).computing_seconds == 0.0
        late_held = backend.stage.hold("orchestrator", late.id)
        held.release()
        await late_held.reached()

        # Read once the late run has its turn, wherever the raise was applied.
        # The bound leaves room for clock granularity.
        joined = await backend.run_of(late.id)
        # Its own execution since then is taken out: what is left is the raise.
        assert joined.scheduling_time - joined.computing_seconds >= 0.4


async def test_yielding_keeps_completed_steps_and_conversations(settings: Settings) -> None:
    async with factory(settings) as backend:
        runs = [await backend.submit("first"), await backend.submit("second")]
        await backend.start()
        await backend.reaches(RunStatus.SUCCEEDED, *(run.id for run in runs))

        for run in runs:
            assert "run.yielded" in await backend.event_types(run.id)
            assert backend.stage.rounds(run.id) == SOLO_ROUNDS
            phases = await backend.phases(run.id)
            assert phases.count("prepare") == 1
            assert phases.count("commit") == 1
            assert backend.implementer.closed_runs.count(run.id) == 1


async def test_a_yielded_run_keeps_its_conversation_open(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, _rival, _held = await yielded_to_rival(backend)

        assert (await backend.run_of(first.id)).status is RunStatus.QUEUED
        assert first.id not in backend.implementer.closed_runs


async def test_yielding_preserves_the_attempt_count(settings: Settings) -> None:
    with_checks(settings, attempts=2)
    async with factory(settings) as backend:
        failing = await backend.submit("never passes")
        rival = await backend.submit("passes")
        backend.gate.failures[failing.id] = 99
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, failing.id)
        await backend.reaches(RunStatus.SUCCEEDED, rival.id)

        assert "run.yielded" in await backend.event_types(failing.id)
        assert backend.stage.rounds(failing.id).count("gate") == 2


async def test_a_yielded_run_continues_after_a_restart(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, _rival, _held = await yielded_to_rival(backend)
        await backend.stop()

    async with factory(settings) as restarted:
        assert (await restarted.run_of(first.id)).status is RunStatus.QUEUED
        await restarted.start()
        await restarted.reaches(RunStatus.SUCCEEDED, first.id)

        # Only the rounds after the first orchestrator round are left.
        assert restarted.stage.rounds(first.id) == SOLO_ROUNDS[1:]
        assert (await restarted.phases(first.id)).count("prepare") == 1


async def test_a_continuing_run_interrupted_mid_step_fails_on_restart(
    settings: Settings,
) -> None:
    async with factory(settings) as backend:
        first, rival, _held = await yielded_to_rival(backend)
        await backend.stop()
        # Take the rival out of the queue, however the stop left it.
        await set_fields(settings.db_path, rival.id, status="succeeded")
        # The process dies with the yielded run claimed again and executing.
        assert (await backend.store.claim_next()).id == first.id

    async with factory(settings) as restarted:
        await restarted.start()
        await restarted.reaches(RunStatus.FAILED, first.id)

        failed = await restarted.run_of(first.id)
        assert failed.error == "backend restarted while the run was executing"
        assert restarted.stage.rounds(first.id) == []


@pytest.mark.parametrize("asking_step", ["orchestrator", "gate"])
async def test_a_question_or_decision_is_raised_without_yielding(
    settings: Settings, asking_step: str
) -> None:
    """The orchestrator's question, or the decision after the last failed check."""
    asks = asking_step == "orchestrator"
    if not asks:
        with_checks(settings, attempts=1)
    async with factory(settings) as backend:
        backend.orchestrator.ask = asks
        first, rival, held = await held_with_rival(backend, role=asking_step)
        backend.gate.failures[first.id] = 99
        rival_held = backend.stage.hold("orchestrator", rival.id)
        held.release()
        await rival_held.reached()

        assert (await backend.run_of(first.id)).status is RunStatus.NEEDS_INPUT
        assert len(await backend.store.list_interrupts(first.id, InterruptStatus.PENDING)) == 1
        assert "run.yielded" not in await backend.event_types(first.id)


async def _assert_decision_raised_without_yielding(backend, run_id: str, held, kind: str):
    """Queue a strictly lower rival, let the held step end, and check the pause."""
    rival = await backend.submit("rival", scheduling_time=BEHIND)
    rival_held = backend.stage.hold("orchestrator", rival.id)
    held.release()
    await rival_held.reached()

    assert (await backend.run_of(run_id)).status is RunStatus.NEEDS_INPUT
    pending = await backend.store.list_interrupts(run_id, InterruptStatus.PENDING)
    assert [interrupt.kind.value for interrupt in pending] == [kind]
    assert "run.yielded" not in await backend.event_types(run_id)


async def test_the_plan_confirm_decision_is_raised_without_yielding(settings: Settings) -> None:
    async with factory(settings) as backend:
        plan = await backend.submit_plan()
        await set_fields(settings.db_path, plan.id, scheduling_time=AHEAD)
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, plan.id)
        held = backend.stage.hold("plan_reviewer", plan.id)
        await backend.answer(plan.id, "The demo area first")
        await held.reached()

        await _assert_decision_raised_without_yielding(backend, plan.id, held, "plan_confirm")


async def test_the_pr_review_decision_is_raised_without_yielding(settings: Settings) -> None:
    stage = Stage(settings.db_path)
    publish_through(settings, stage)
    async with factory(settings, stage) as backend:
        run = await backend.submit(scheduling_time=AHEAD, repo="owner/name")
        held = stage.hold("publish", run.id)
        await backend.start()
        await held.reached()

        await _assert_decision_raised_without_yielding(backend, run.id, held, "pr_review")
        assert (await backend.run_of(run.id)).pr_number == 9


async def test_cancelling_a_yielded_run_cancels_it(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, rival, rival_held = await yielded_to_rival(backend)

        await backend.store.request_cancel(first.id)

        assert (await backend.run_of(first.id)).status is RunStatus.CANCELLED
        rival_held.release()
        await backend.reaches(RunStatus.SUCCEEDED, rival.id)
        assert (await backend.run_of(first.id)).status is RunStatus.CANCELLED
        assert backend.stage.rounds(first.id) == ["orchestrator"]


async def test_a_cancel_during_a_step_beats_the_yield(settings: Settings) -> None:
    async with factory(settings) as backend:
        first, rival, held = await held_with_rival(backend)
        await backend.store.request_cancel(first.id)
        held.release()
        await backend.reaches(RunStatus.SUCCEEDED, rival.id)
        await backend.reaches(RunStatus.CANCELLED, first.id)

        assert "run.yielded" not in await backend.event_types(first.id)
        assert backend.stage.rounds(first.id) == ["orchestrator"]


async def test_an_answer_is_applied_once_across_yields(settings: Settings) -> None:
    async with factory(settings, ask=True) as backend:
        run = await backend.submit()
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, run.id)
        seen = len(await backend.turns(run.id))

    async with factory(settings, ask=True) as restarted:
        # Both runs are queued before the worker starts, so they take turns.
        await restarted.answer(run.id, "Yes, add a test")
        await restarted.submit("competitor")
        await restarted.start()
        await restarted.reaches(RunStatus.SUCCEEDED, run.id)

        assert "run.yielded" in (await restarted.turns(run.id))[seen:]
        agent = restarted.implementer
        sent = zip(agent.sent_runs, agent.sent_orders, strict=True)
        (task,) = [task for owner, task in sent if owner == run.id]
        assert "Yes, add a test" in as_text(task)
        assert await restarted.store.list_interrupts(run.id, InterruptStatus.PENDING) == []


async def test_a_verification_resume_is_applied_once_across_yields(settings: Settings) -> None:
    with_checks(settings, attempts=1)
    async with factory(settings) as backend:
        run = await backend.submit()
        backend.gate.failures[run.id] = 1
        await backend.start()
        await backend.reaches(RunStatus.NEEDS_INPUT, run.id)
        await backend.answer(run.id, "Cancel")
        await backend.reaches(RunStatus.CANCELLED, run.id)
        seen = len(await backend.turns(run.id))

    async with factory(settings) as restarted:
        await restarted.store.requeue_for_verification(run.id)
        await restarted.submit("competitor")
        await restarted.start()
        await restarted.reaches(RunStatus.SUCCEEDED, run.id)

        assert "run.yielded" in (await restarted.turns(run.id))[seen:]
        # One more check round and no code round.
        assert restarted.stage.rounds(run.id) == ["gate"]
        assert (await restarted.event_types(run.id)).count("run.resumed_verification") == 1


async def test_a_run_alone_keeps_its_outcome_and_phases(settings: Settings) -> None:
    async with factory(settings) as backend:
        run = await backend.submit()
        await backend.start()
        await backend.reaches(RunStatus.SUCCEEDED, run.id)

        assert (await backend.phases(run.id))[:7] == [
            "prepare",
            "orchestrator",
            "tester",
            "orchestrator",
            "implementer",
            "orchestrator",
            "commit",
        ]
        assert "run.yielded" not in await backend.event_types(run.id)
        assert backend.stage.rounds(run.id) == SOLO_ROUNDS
        assert (await backend.run_of(run.id)).commit_sha
