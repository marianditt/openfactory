"""Issue #76: first gate pass records progress and resets the shared attempt counter.

These tests are falsifying: they assert the passed_gates record and the
first-pass-only reset semantics, including suppression during verification
resume and accepted-problems reruns.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from support import (
    GATE_CHECKS,
    RecordingGate,
    _answer,
    _cancel,
    _escalation,
    _execute_next,
    _graph,
    _relay_roles,
    _state,
    new_store,
    run_helpers,
    status_of,
)

from openfactory.automation.runner import GraphRunner
from openfactory.checks import CheckResult, GateOutcome
from openfactory.config import Settings
from openfactory.connectors.repos import register_repo_provider
from openfactory.models import CheckSpec, QualityExceptionCreate, RunStatus
from openfactory.quality import Finding, QualityOutcome
from openfactory.store import Store
from openfactory.testing import FakeAgent, FakeOrchestratorAgent, FixtureRepoProvider
from openfactory.testing.agents import commit_call, hand_in

_start, _started, _paused = run_helpers("Add a helper")
_CHECKS_AND_TESTS = [
    CheckSpec(name="static", command="make lint"),
    CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush"),
]

register_repo_provider("fixture", FixtureRepoProvider)


@pytest.fixture
def settings(demo_settings, gate_checks) -> Settings:  # noqa: ARG001 - patches what the gates find
    return demo_settings(repo_connector="fixture")


class ScriptedQualityGate:
    def __init__(self, order: list[str] | None = None, outcomes: list[QualityOutcome] | None = None) -> None:
        self.order = order if order is not None else []
        self.outcomes = list(outcomes or [])

    async def run(self, workspace: Path, *, run_id: str, note):  # noqa: ARG002
        self.order.append("quality")
        if self.outcomes:
            return self.outcomes.pop(0)
        return QualityOutcome([])


def _finding(name: str = "too_complex", line: int = 1) -> Finding:
    return Finding(
        analyzer="lizard",
        rule=name,
        file="app.py",
        line=line,
        code=f"def {name}(value):",
        message="Complexity is 12, the limit is 10.",
        fix="Split the function.",
        fingerprint=name,
    )


class _CommitsOnRequest(FakeOrchestratorAgent):
    """Delegates like the fake orchestrator until told to commit without a delegate."""

    commits_only = False

    async def send(self, **kwargs):
        if self.commits_only:
            return hand_in(self.agent, kwargs["request"], commit_call("Commit as it stands"))
        return await super().send(**kwargs)


def _committing_roles(settings: Settings, gate: RecordingGate, quality: ScriptedQualityGate):
    """The implementer, and the other roles around a `_CommitsOnRequest` orchestrator."""
    _, tester, implementer = _relay_roles(settings)
    roles = {
        "orchestrator": _CommitsOnRequest(settings),
        "tester": tester,
        "gate": gate,
        "quality_gate": quality,
    }
    return implementer, roles


async def _continue_with_direct_commits(
    store: Store, runner: GraphRunner, run_id: str, roles: dict, implementer: FakeAgent
) -> dict:
    """Continue with no delegate round; quality fails once, then every gate passes."""
    roles["orchestrator"].commits_only = True
    gate, tester = roles["gate"], roles["tester"]
    gate.fail_stages, gate.fail_times = {}, 0
    worked = len(tester.sent_orders), len(implementer.sent_orders)
    ran = len(gate.order)

    assert await _answer(store, runner, run_id, "Continue") is RunStatus.SUCCEEDED

    assert (len(tester.sent_orders), len(implementer.sent_orders)) == worked
    assert gate.order[ran:] == [
        "gate:precommit",
        "quality",  # fails: the count is 1 when the later gates pass
        "gate:precommit",
        "quality",
        "gate:prepush",
    ]
    return await _state(runner, run_id)


def _passed(values: dict) -> list[str]:
    return list(values.get("passed_gates") or [])


async def _accept_quality_findings(store: Store, run_id: str) -> None:
    escalation = await _escalation(store, run_id)
    run = await store.get_run(run_id)
    assert run is not None
    findings = list((escalation.payload or {}).get("findings") or [])
    assert findings
    items = [
        QualityExceptionCreate(
            scope="finding",
            reason="Accepted by a human.",
            expires_on=None,
            rule=f["rule"],
            file=f["file"],
            fingerprint=f.get("fingerprint"),
        )
        for f in findings
    ]
    result = await store.grant_quality_exceptions(escalation, run.repo or "", items, prompt=None)
    assert result is not None


async def _accept_after_checks_passed(store: Store, runner: GraphRunner, run_id: str) -> None:
    """With only checks recorded after one attempt, accept the findings and rerun."""
    await _escalation(store, run_id)
    before = await _state(runner, run_id)
    assert _passed(before) == ["checks"]
    assert before.get("attempts") == 1

    await _accept_quality_findings(store, run_id)
    await _execute_next(store, runner)


async def _cancel_then_fail_tests_on_resume(
    store: Store, runner: GraphRunner, run_id: str, gate: RecordingGate
) -> dict:
    """Cancel, resume verification with a failing tests gate; return the paused state."""
    await _cancel(store, runner, run_id)
    gate.fail_stages = {"prepush": 1}
    gate.fail_times = 0
    await store.requeue_for_verification(run_id)
    await _execute_next(store, runner)
    await status_of(store, run_id, RunStatus.NEEDS_INPUT)
    return await _state(runner, run_id)


async def test_first_real_pass_records_gate_and_resets_attempts(settings: Settings) -> None:
    # Checks fails once (spends 1 attempt), then passes: first pass must reset
    # attempts to 0 and record checks. Tests fails once later: its first pass
    # must reset again and record tests. Quality passes on every round.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 2
    order: list[str] = []
    store = await new_store(settings)
    gate = RecordingGate(settings, order, fail_stages={"precommit": 1, "prepush": 1})

    async with _graph(
        settings,
        store,
        FakeAgent(settings, ask=False),
        gate=gate,
        quality_gate=ScriptedQualityGate(order),
    ) as runner:
        run = await _start(store, runner, "Record first passes")
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        values = await _state(runner, run.id)

    assert _passed(values) == ["checks", "quality", "tests"]
    assert values.get("attempts") == 0
    # Both gates actually failed once then passed again, so the run only
    # survived because the first checks pass reset the shared counter. The
    # tests failure sends the change through checks once more.
    assert order.count("gate:precommit") == 3
    assert order.count("gate:prepush") == 2


async def test_later_pass_of_recorded_gate_does_not_reset_or_duplicate(settings: Settings) -> None:
    # checks+quality pass (and would be recorded); tests fails twice. The
    # repeated checks/quality passes on the second round must NOT reset
    # attempts, so the second test failure reaches the limit and escalates.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 2
    order: list[str] = []
    gate = RecordingGate(settings, order, fail_stages={"prepush": 2})

    async with _paused(
        settings,
        FakeAgent(settings, ask=False),
        "Do not reset on repeat pass",
        gate=gate,
        quality_gate=ScriptedQualityGate(order),
    ) as (store, runner, run):
        values = await _state(runner, run.id)
        pending = await _escalation(store, run.id)

    assert "attempt" in (pending.body or "").lower()
    assert values.get("attempts") == 2
    assert _passed(values) == ["checks", "quality"]
    assert order == [
        "gate:precommit",
        "quality",
        "gate:prepush",  # fail 1 (records checks+quality, then counts this failure)
        "gate:precommit",
        "quality",
        "gate:prepush",  # fail 2 -> limit
    ]


async def test_skipped_and_unavailable_gates_do_not_record_or_reset(settings: Settings) -> None:
    # Checks stage skipped (no precommit specs). Quality is unavailable first:
    # that escalates immediately (before tests run). After Try again, quality
    # genuinely passes (first real pass) but tests fail; a later tests failure
    # reaches the limit. Skipped/unavailable never record or reset.
    GATE_CHECKS[:] = [CheckSpec(name="tests", command="python3 -m pytest -q", stage="prepush")]
    settings.attempts = 2
    order: list[str] = []
    quality = ScriptedQualityGate(
        order,
        [
            QualityOutcome([], unavailable=True, error="analyzer crashed"),
            QualityOutcome([]),
            QualityOutcome([]),
            QualityOutcome([]),
        ],
    )
    gate = RecordingGate(settings, order, fail_stages={"prepush": 3})

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        "Skipped and unavailable do not count",
        gate=gate,
        quality_gate=quality,
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        first = await _state(runner, run.id)
        await _escalation(store, run.id, "unavailable")
        # Unavailable quality escalated before tests; checks was skipped.
        assert _passed(first) == []
        assert first.get("attempts", 0) == 0
        assert order.count("gate:prepush") == 0
        assert order.count("quality") == 1

        # Try again: quality passes (real first pass) then tests fail; repeated
        # rounds drive to the limit on tests failures.
        await _answer(store, runner, run.id, "Try again")
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        values = await _state(runner, run.id)
        await _escalation(store, run.id)

    # checks was skipped every round; quality's only real pass was after recovery.
    assert _passed(values) == ["quality"]
    assert values.get("attempts") == 2
    assert order.count("quality") == 3  # unavailable + 2 real rounds (second hits limit)
    assert order.count("gate:prepush") == 2  # never reached on unavailable round


async def test_unavailable_checks_gate_does_not_record_or_reset(settings: Settings) -> None:
    class UnavailableGate:
        def __init__(self) -> None:
            self.calls = 0

        async def run(self, workspace, checks, **options):  # noqa: ARG002
            self.calls += 1
            failure = CheckResult("static", "make lint", output="no daemon")
            return GateOutcome([failure], unavailable=True)

    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    gate = UnavailableGate()

    async with _paused(
        settings,
        FakeAgent(settings, ask=False),
        "Unavailable checks",
        gate=gate,
        quality_gate=ScriptedQualityGate(),
    ) as (store, runner, run):
        await _escalation(store, run.id, "unavailable")
        values = await _state(runner, run.id)

    assert _passed(values) == []
    assert values.get("attempts", 0) == 0


async def test_verification_resume_suppresses_record_and_reset(settings: Settings) -> None:
    # A real failure escalates (attempts reaches 1). Cancel, then resume
    # verification. During resume_verify the gate passes but must NOT record or
    # reset (attempts stays 1). The run succeeds without recording passed gates.
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    gate = RecordingGate(settings, [], fail_stages={"precommit": 1})

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        "Resume suppresses first-pass",
        gate=gate,
        quality_gate=ScriptedQualityGate(),
    ) as (store, runner, run):
        await _cancel(store, runner, run.id)

        gate.fail_stages = {}
        gate.fail_times = 0
        await store.requeue_for_verification(run.id)
        await _execute_next(store, runner)
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        values = await _state(runner, run.id)

    # resume_verify is cleared when an agent works on the change, not merely
    # because verification succeeded; do not assert its value here.
    assert _passed(values) == []
    assert values.get("attempts") == 1


async def test_verification_resume_failure_escalates_and_later_agent_work_allows_record(
    settings: Settings,
) -> None:
    # Checks fails -> escalate (attempt 1). Resume verification: checks passes
    # (suppressed, no record/reset) but the failing tests gate still counts, so
    # attempts becomes 2 and the run escalates immediately (no fresh budget).
    # Then Continue re-enters orchestrator which delegates to implementer (agent
    # works, clears resume_verify). Next real first passes record and reset.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 1
    orchestrator, tester, implementer = _relay_roles(settings)
    gate = RecordingGate(settings, [], fail_stages={"precommit": 1})

    async with _started(
        settings,
        implementer,
        "Resume then agent works",
        orchestrator=orchestrator,
        tester=tester,
        gate=gate,
        quality_gate=ScriptedQualityGate(),
    ) as (store, runner, run):
        # Resume: checks passes (suppressed) but tests fail -> escalation.
        mid = await _cancel_then_fail_tests_on_resume(store, runner, run.id, gate)
        assert _passed(mid) == []
        # checks pass was suppressed (no reset) and tests failure incremented.
        assert mid.get("attempts") == 2

        # Continue: orchestrator re-enters, delegates; agent works clears
        # resume_verify, then gates run and should record/reset on first pass.
        gate.fail_stages = {}
        gate.fail_times = 0
        status = await _answer(store, runner, run.id, "Continue")
        final = await _state(runner, run.id)

    assert status is RunStatus.SUCCEEDED
    assert "checks" in _passed(final)
    assert "tests" in _passed(final)
    assert final.get("attempts") == 0


async def test_accepted_problems_rerun_suppresses_record_and_reset(settings: Settings) -> None:
    # Checks passes (recorded), quality fails with a finding => escalation.
    # Human accepts problems, gates rerun (gate_rerun). During rerun checks
    # passes again and quality passes, but neither is recorded/reset.
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 1
    order: list[str] = []
    gate = RecordingGate(settings, order)
    quality = ScriptedQualityGate(order, [QualityOutcome([_finding()]), QualityOutcome([])])

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        "Accepted problems suppress",
        gate=gate,
        quality_gate=quality,
    ) as (store, runner, run):
        await _accept_after_checks_passed(store, runner, run.id)
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        after = await _state(runner, run.id)

    assert _passed(after) == ["checks"]
    assert "quality" not in _passed(after)
    assert after.get("attempts") == 1


async def test_a_failed_rerun_asks_the_human_even_with_attempts_left(settings: Settings) -> None:
    """Whoever accepted the findings decides again, before any agent does."""
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 1
    gate = RecordingGate(settings, [], fail_stages={"prepush": 1})
    quality = ScriptedQualityGate(outcomes=[QualityOutcome([_finding()])])
    implementer = FakeAgent(settings, ask=False)

    async with _paused(
        settings, implementer, "Accept, then fail", gate=gate, quality_gate=quality
    ) as (store, runner, run):
        rounds = len(implementer.sent_orders)
        settings.attempts = 3  # raised while the run waits
        await _accept_after_checks_passed(store, runner, run.id)

        await _escalation(store, run.id, "tests")
        assert len(implementer.sent_orders) == rounds


async def test_after_accepted_problems_agent_work_clears_suppression(settings: Settings) -> None:
    # Quality fails -> human accepts problems (rerun suppresses) while gate_rerun
    # is active. The accepted rerun passes quality (suppressed) but we force a
    # real tests failure during that same rerun so it escalates. Continue then
    # causes an agent (implementer) to work, clearing rerun suppression; the next
    # genuine quality pass records and resets.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 1
    order: list[str] = []
    orchestrator, tester, implementer = _relay_roles(settings)
    # quality: fail (initial) -> escalate; pass on accepted rerun (suppressed);
    # then pass on post-agent rounds.
    quality = ScriptedQualityGate(
        order,
        [QualityOutcome([_finding()]), QualityOutcome([]), QualityOutcome([]), QualityOutcome([])],
    )
    # tests fail on the accepted rerun (while gate_rerun active) to force a real
    # escalation, then pass after agent work.
    gate = RecordingGate(settings, order, fail_stages={"prepush": 1})

    async with _started(
        settings,
        implementer,
        "Accepted then agent works",
        orchestrator=orchestrator,
        tester=tester,
        gate=gate,
        quality_gate=quality,
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        await _accept_after_checks_passed(store, runner, run.id)
        # accepted rerun: quality passed but was suppressed; tests failed => escalate
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        mid = await _state(runner, run.id)
        assert "quality" not in _passed(mid)  # suppressed during accepted rerun
        assert "tests" not in _passed(mid)

        # Continue -> orchestrator delegates to implementer (agent works, clears
        # gate_rerun), then gates run; quality passes and should record/reset.
        gate.fail_stages = {}
        gate.fail_times = 0
        status = await _answer(store, runner, run.id, "Continue")
        final = await _state(runner, run.id)

    assert status is RunStatus.SUCCEEDED
    assert "quality" in _passed(final)
    assert final.get("attempts") == 0


async def test_continue_keeps_passed_gates_but_resets_counters(settings: Settings) -> None:
    # Checks passes (recorded) then tests fail twice -> escalation at limit.
    # Continue must keep passed_gates but reset attempts so the next failure
    # batch starts fresh (not immediate escalation).
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 2
    orchestrator, tester, implementer = _relay_roles(settings)
    # Cumulative: fail prepush twice (hits limit), then once more after Continue,
    # then pass. If Continue failed to reset attempts, the 3rd failure would escalate.
    gate = RecordingGate(settings, [], fail_stages={"prepush": 3})

    async with _paused(
        settings,
        implementer,
        "Continue keeps passed gates",
        orchestrator=orchestrator,
        tester=tester,
        gate=gate,
        quality_gate=ScriptedQualityGate(),
    ) as (store, runner, run):
        before = await _state(runner, run.id)
        assert "checks" in _passed(before)
        assert "quality" in _passed(before)

        # Keep cumulative threshold at 3: next (3rd) prepush fails once after Continue, then passes.
        await _answer(store, runner, run.id, "Continue")
        run_after = await store.get_run(run.id)
        assert run_after is not None
        if run_after.status is RunStatus.NEEDS_INPUT:
            final = await _state(runner, run.id)
            assert "checks" in _passed(final)
            pytest.fail("Continue did not reset attempt counter (escalated again immediately)")
        final = await _state(runner, run.id)

    assert run_after.status is RunStatus.SUCCEEDED
    assert "checks" in _passed(final)
    assert "quality" in _passed(final)
    assert "tests" in _passed(final)


async def test_verification_resume_after_limit_still_escalates_on_new_failure(
    settings: Settings,
) -> None:
    # At limit: checks failed and escalated. Cancel, resume verification.
    # During resume, checks passes (must NOT reset attempts / not record) and
    # tests then fail — this must escalate immediately (no fresh budget). The
    # failed tests gate increments attempts while the passing checks did not reset.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 1
    gate = RecordingGate(settings, [], fail_stages={"precommit": 1})

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        "Limit then resume",
        gate=gate,
        quality_gate=ScriptedQualityGate(),
    ) as (store, runner, run):
        # resume: checks passes (suppressed) but tests fails -> must escalate now
        values = await _cancel_then_fail_tests_on_resume(store, runner, run.id, gate)

    assert _passed(values) == []
    # No reset from the passing checks; the tests failure incremented the counter.
    assert values.get("attempts") == 2


async def test_no_new_gate_pass_still_escalates_at_limit(settings: Settings) -> None:
    # Same gates keep failing; no gate ever passes. Must escalate at limit.
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    gate = RecordingGate(settings, [], fail_stages={"precommit": 99})
    quality = ScriptedQualityGate([], [QualityOutcome([_finding()])] * 10)

    async with _paused(
        settings,
        FakeAgent(settings, ask=False),
        "No new gate passes",
        gate=gate,
        quality_gate=quality,
    ) as (store, runner, run):
        values = await _state(runner, run.id)
        await _escalation(store, run.id)

    assert values.get("attempts") == 2
    assert _passed(values) == []


async def test_quality_first_pass_resets_attempts_on_its_own(settings: Settings) -> None:
    # Checks passes before anything is counted. Quality's failure is the only
    # attempt, so only quality's own first pass can bring the count back to 0.
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    order: list[str] = []
    quality = ScriptedQualityGate(order, [QualityOutcome([_finding()])])

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        "Quality resets alone",
        gate=RecordingGate(settings, order),
        quality_gate=quality,
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        values = await _state(runner, run.id)

    assert order == ["gate:precommit", "quality", "gate:precommit", "quality"]
    assert _passed(values) == ["checks", "quality"]
    assert values.get("attempts") == 0


async def test_checks_first_pass_resets_attempts_on_its_own(settings: Settings) -> None:
    # Checks fails once, then passes; quality never passes. A second quality
    # round happens only if the checks pass had set the count back to 0.
    GATE_CHECKS[:] = [CheckSpec(name="static", command="make lint")]
    settings.attempts = 2
    order: list[str] = []
    gate = RecordingGate(settings, order, fail_stages={"precommit": 1})
    quality = ScriptedQualityGate(order, [QualityOutcome([_finding()])] * 2)

    async with _paused(
        settings,
        FakeAgent(settings, ask=False),
        "Checks resets alone",
        gate=gate,
        quality_gate=quality,
    ) as (_store, runner, run):
        values = await _state(runner, run.id)

    assert order == ["gate:precommit", "gate:precommit", "quality", "gate:precommit", "quality"]
    assert _passed(values) == ["checks"]
    assert values.get("attempts") == 2


async def test_verification_resume_stays_suppressed_through_a_direct_commit(
    settings: Settings,
) -> None:
    # No gate passes before the resume. After Continue only the orchestrator
    # acts, so no later pass may be recorded or reset the count.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 2
    order: list[str] = []
    gate = RecordingGate(settings, order, fail_stages={"precommit": 2})
    quality = ScriptedQualityGate(order, [QualityOutcome([]), QualityOutcome([_finding()])])
    implementer, roles = _committing_roles(settings, gate, quality)

    async with _started(settings, implementer, "Resume, then commit", **roles) as (
        store,
        runner,
        run,
    ):
        mid = await _cancel_then_fail_tests_on_resume(store, runner, run.id, gate)
        assert _passed(mid) == []
        assert mid.get("attempts") == 3
        final = await _continue_with_direct_commits(store, runner, run.id, roles, implementer)

    assert _passed(final) == []
    assert final.get("attempts") == 1


async def test_accepted_problems_stay_suppressed_through_a_direct_commit(
    settings: Settings,
) -> None:
    # Checks is recorded before quality fails up to the limit. After the accepted
    # rerun and Continue only the orchestrator acts: quality and tests pass for
    # the first time, and neither may be recorded or reset the count.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 2
    order: list[str] = []
    gate = RecordingGate(settings, order, fail_stages={"prepush": 1})
    failed = QualityOutcome([_finding()])
    # The accepted finding no longer fails quality, so the failure after Continue
    # needs one that was not accepted.
    unaccepted = QualityOutcome([_finding("too_long")])
    quality = ScriptedQualityGate(order, [failed, failed, QualityOutcome([]), unaccepted])
    implementer, roles = _committing_roles(settings, gate, quality)

    async with _paused(settings, implementer, "Accept, then commit", **roles) as (
        store,
        runner,
        run,
    ):
        await _accept_quality_findings(store, run.id)
        await _execute_next(store, runner)
        await status_of(store, run.id, RunStatus.NEEDS_INPUT)
        mid = await _state(runner, run.id)
        assert _passed(mid) == ["checks"]
        assert mid.get("attempts") == 2  # the accepted rerun's failure counts nothing
        final = await _continue_with_direct_commits(store, runner, run.id, roles, implementer)

    assert _passed(final) == ["checks"]
    assert final.get("attempts") == 1


async def test_no_repository_changes_skips_gates_without_recording(settings: Settings) -> None:
    # Orchestrator commits immediately with no delegate work; nothing changed so
    # checks/quality/tests are skipped and must not be recorded as passed.
    GATE_CHECKS[:] = _CHECKS_AND_TESTS
    settings.attempts = 2
    orchestrator = FakeOrchestratorAgent(settings, call=commit_call("No change"))
    order: list[str] = []
    gate = RecordingGate(settings, order)

    async with _started(
        settings,
        FakeAgent(settings, ask=False),
        "No changes",
        orchestrator=orchestrator,
        gate=gate,
        quality_gate=ScriptedQualityGate(order),
    ) as (store, runner, run):
        await status_of(store, run.id, RunStatus.SUCCEEDED)
        values = await _state(runner, run.id)

    assert _passed(values) == []
    assert values.get("attempts", 0) == 0
    assert order == []
