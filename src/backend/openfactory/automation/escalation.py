"""What the escalation asks the human, and what the answer changes.

Its interrupt names its `origin` — the failing gate's stage label, the
implementation reviewer, the rebase conflicts, the relay that kept delegating
without committing, the orchestrator that tried to commit past an unresolved
conflict, a delegate whose real file changes crossed its role view, or a role
whose decision could not satisfy its closed result protocol — carrying that
loop's failure feedback. That is deliberately nothing like a clarify's routing:
an escalation parks the whole run on one decision, never one role's session.
The answer is one of the listed choices (buttons in the cockpit; the respond
API refuses anything else), optionally beside a remark, which reaches the next
agent that decides something.

Continue behaves as if the human were not in the loop: every counter — the
shared attempts and the per-role delegate rounds — resets and `orchestrator`
re-runs with the same failure context, just as a below-bound loop would, then
the amended commit moves through rebase → checks → tests →
implementation_reviewer again. No feedback is synthesized and no relay is
statically selected: the orchestrator decides. The surgical exception is a
violation Continue (`conflict_ignored`, `view_violation`, or
`protocol_breach`): the decision was about the violation, not about buying
another batch of attempts, so only the violation flag clears and the counters
keep their counts. Checks that Docker cannot run (`unavailable`) are simply
tried again, back through the rebase. Cancel ends the run as cancelled at
escalation, which keeps it eligible to resume later for verification only.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..agents.base import AgentRole, ConflictReport
from ..checks import PRECOMMIT, PREPUSH
from ..gate_reports import failed_steps, load_round, read_output
from ..models import (
    GATE_CANCEL,
    GATE_CHOICES,
    GATE_DESTRUCTIVE,
    GATE_RETRY,
    EscalationOrigin,
    GateRound,
    ProtocolBreach,
    ViewViolation,
)
from .nodes import joined_remarks
from .state import RunState

# How much of a report an event or a question carries.
REPORT_IN_EVENT = 2000


@dataclass
class EscalationCase:
    origin: EscalationOrigin
    title: str
    question: str
    cancel_detail: str
    overrides: dict = field(default_factory=dict)


def escalation_case(state: RunState, bound: int) -> EscalationCase:
    """Why the run is parked; `bound` is the configured attempt limit."""
    return _broken_rule_case(state) or _loop_case(state, bound)


def escalation_payload(state: RunState, case: EscalationCase) -> dict:
    payload: dict = {
        "kind": "escalation",
        "choices": list(GATE_CHOICES),
        "destructive": list(GATE_DESTRUCTIVE),
        "title": case.title,
        "question": case.question,
        **case.overrides,
        "origin": str(case.origin),
    }
    if case.origin is EscalationOrigin.QUALITY:
        payload["findings"] = state.get("quality_findings") or []
    return payload


def continue_updates(
    state: RunState, origin: EscalationOrigin, answer: object, note: str | None
) -> RunState:
    """The state changes of a Continue (or Retry) answer.

    The gates may run again before any agent does, so the remark waits in
    `answer`, beside one from an earlier decision that no agent has read yet.
    """
    return {
        "answer": joined_remarks(state.get("answer"), note),
        **_after_continue(state, origin, answer),
    }


def _after_continue(state: RunState, origin: EscalationOrigin, answer: object) -> RunState:
    if origin is EscalationOrigin.PROTOCOL_BREACH:
        # Surgical: return to the role whose decision breached the contract,
        # with the human's remark. Nothing is counted and no decision is
        # synthesized.
        breach = state.get("protocol_breach")
        assert breach is not None
        return {"protocol_breach": None, "escalation_return": breach.role}
    if origin is EscalationOrigin.CONFLICT_IGNORED:
        # Surgical: only the violation flag clears (the conflict stays for
        # the orchestrator to delegate).
        return {"conflict_ignored": False, "escalation_return": None}
    if origin is EscalationOrigin.VIEW_VIOLATION:
        # Surgical: the offending files stay in the workspace for the
        # orchestrator to direct away, and nothing is counted.
        return {"view_violation": None, "escalation_return": None}
    if origin is EscalationOrigin.QUALITY and isinstance(answer, dict) and answer.get("granted"):
        # The human excepted findings: run the gates again, with no agent
        # round and the attempts as they were.
        return {
            "check_report": None,
            "check_stage": None,
            "gate_rerun": True,
            "escalation_return": "rebase",
        }
    if origin is EscalationOrigin.UNAVAILABLE:
        return {
            "check_report": None,
            "check_stage": None,
            "checks_unavailable": False,
            "escalation_return": "rebase",
        }
    # The orchestrator re-delegates from its own session's context; the
    # failure feedback stays in state for this one Continue and is spent when
    # `orchestrator` consumes it. Every counter resets, so Continue buys a
    # full cycle, whatever loop reached the bound.
    return {
        "attempts": 0,
        "tester_rounds": 0,
        "implementer_rounds": 0,
        "escalation_return": None,
    }


def _broken_rule_case(state: RunState) -> EscalationCase | None:
    """A role broke a rule; nothing was counted."""
    breach = state.get("protocol_breach")
    if breach is not None:
        return _breach_case(breach)
    violation = state.get("view_violation")
    if violation is not None:
        return _violation_case(violation)
    if state.get("conflict_ignored"):
        conflict = state.get("conflict_report")
        assert conflict is not None
        return _ignored_conflict_case(conflict)
    return None


def _loop_case(state: RunState, bound: int) -> EscalationCase:
    """A failure loop reached its bound, or the checks could not run."""
    relay = _relay_case(state, bound)
    if relay is not None:
        return relay
    report = _failed_round(state)
    if state.get("checks_unavailable"):
        assert report is not None
        return _unavailable_case(report, _last_output(state, report))
    return _judged_case(state, report)


def _failed_round(state: RunState) -> GateRound | None:
    round_id = state.get("check_report")
    return load_round(Path(state["workspace"]), round_id) if round_id else None


def _last_output(state: RunState, report: GateRound) -> str:
    """The end of the round's last output, where the reason comes last."""
    output = read_output(Path(state["workspace"]), report, report.steps[-1])
    return output.strip()[-REPORT_IN_EVENT:]


def _relay_case(state: RunState, bound: int) -> EscalationCase | None:
    """A loop with no gate or review behind it: conflicts, or endless delegating."""
    if state.get("check_stage") or state.get("check_report"):
        return None
    if state.get("review_feedback") is not None:
        return None
    conflict = state.get("conflict_report")
    if conflict is not None:
        return _conflicts_case(conflict, state.get("attempts") or 0)
    tester = state.get("tester_rounds") or 0
    implementer = state.get("implementer_rounds") or 0
    if max(tester, implementer) > bound:
        return _delegates_case(tester, implementer, bound)
    return None


def _judged_case(state: RunState, report: GateRound | None) -> EscalationCase:
    """The gate or the implementation reviewer that keeps failing."""
    stage = state.get("check_stage")
    feedback = state.get("review_feedback")
    attempts = state.get("attempts") or 0
    if stage or report or feedback is None:
        return _gate_case(stage or PRECOMMIT, report, attempts)
    return _rejection_case(feedback.render(), attempts)


def _breach_case(breach: ProtocolBreach) -> EscalationCase:
    # The role could not produce a decision from its closed option set even
    # after one correction in its own session. No decision is guessed and the
    # run never fails.
    role = AgentRole(breach.role).label
    detail = breach.detail[:REPORT_IN_EVENT]
    return EscalationCase(
        origin=EscalationOrigin.PROTOCOL_BREACH,
        title=f"The {role} could not make a valid decision",
        question=(
            f"The {role} returned an unusable result even after one "
            "correction round. No decision was guessed and no round was "
            f"counted. Continue with the {role}, or cancel the run?\n\n"
            f"{detail}"
        ),
        cancel_detail=f"the {role} could not satisfy the result protocol:\n{detail}",
    )


def _violation_case(violation: ViewViolation) -> EscalationCase:
    # A delegate's derived changes crossed its role view: source content from
    # the tester, test content from the implementer. The offending files are
    # still in the workspace.
    paths = ", ".join(violation.offenders) or "(none reported)"
    bounds = ", ".join(violation.bounds) or "none declared"
    return EscalationCase(
        origin=EscalationOrigin.VIEW_VIOLATION,
        title=f"The {violation.role} crossed its role view",
        question=(
            f"The {violation.role} changed files outside its view — "
            "test content and source content must not cross roles. "
            "Nothing was committed and no round was counted. Continue "
            "with the orchestrator (it should direct the offending "
            "changes away), or cancel the run?\n\n"
            f"Offending paths: {paths}\n\n"
            f"Role bounds ({violation.role}): {bounds}"
        ),
        cancel_detail=f"the {violation.role} changed files outside its view ({paths})",
    )


def _ignored_conflict_case(conflict: ConflictReport) -> EscalationCase:
    paths = ", ".join(conflict.conflicts) or "(none reported)"
    output = conflict.output.strip()[:REPORT_IN_EVENT]
    return EscalationCase(
        origin=EscalationOrigin.CONFLICT_IGNORED,
        title="The orchestrator ignored the conflict",
        question=(
            "The orchestrator chose to commit while the rebase still has "
            "unresolved conflicts — committing is not available until "
            "they are resolved and the rebase has continued. Continue "
            "with the orchestrator (it should delegate the resolution), "
            "or cancel the run?\n\n"
            f"Conflicted paths: {paths}\n\n"
            f"{output}"
        ),
        cancel_detail=(
            "the orchestrator tried to commit past unresolved rebase "
            f"conflicts ({paths}):\n"
            f"{output}"
        ),
    )


def _conflicts_case(conflict: ConflictReport, attempts: int) -> EscalationCase:
    paths = ", ".join(conflict.conflicts) or "(none reported)"
    output = conflict.output.strip()[:REPORT_IN_EVENT]
    return EscalationCase(
        origin=EscalationOrigin.CONFLICTS,
        title="Rebase conflicts keep recurring",
        question=(
            f"The rebase stopped with conflicts {attempts} attempt(s). "
            "Continue with the orchestrator, or cancel the run?\n\n"
            f"Conflicted paths: {paths}\n\n"
            f"{output}"
        ),
        cancel_detail=f"the rebase conflicted {attempts} time(s):\n{output}",
    )


def _delegates_case(tester: int, implementer: int, bound: int) -> EscalationCase:
    return EscalationCase(
        origin=EscalationOrigin.DELEGATES,
        title="The relay never commits",
        question=(
            "The orchestrator has called the tester "
            f"{tester} time(s) and the implementer "
            f"{implementer} time(s) since the last commit — past "
            f"the {bound}-round bound. Continue with "
            "the orchestrator, or cancel the run?"
        ),
        cancel_detail=(
            f"the orchestrator delegated {tester} tester "
            f"round(s) and {implementer} implementer round(s) "
            "without committing"
        ),
    )


def _unavailable_case(report: GateRound, detail: str) -> EscalationCase:
    """Whoever runs the machine needs the reason itself, not only where it is."""
    quality = report.gate == "quality"
    subject = "quality gate" if quality else "checks"
    return EscalationCase(
        origin=EscalationOrigin.UNAVAILABLE,
        title="The quality gate can't run" if quality else "The checks can't start",
        question=(
            f"Docker could not run the {subject}. The change is safe, and no "
            "attempt was counted. Solve the problem below on the machine "
            "that runs OpenFactory, then try again.\n\n"
            f"{detail}"
        ),
        cancel_detail=f"the checks could not start:\n{detail}",
        overrides={"choices": [GATE_RETRY, GATE_CANCEL]},
    )


def _gate_case(stage: str, report: GateRound | None, attempts: int) -> EscalationCase:
    origin = {
        PREPUSH: EscalationOrigin.TESTS,
        "quality": EscalationOrigin.QUALITY,
    }.get(stage, EscalationOrigin.CHECKS)
    detail = failed_steps(report) if report else ""
    return EscalationCase(
        origin=origin,
        title="QA gate keeps failing",
        question=(
            f"The agent did not make the {origin} gate pass "
            f"{attempts} attempt(s). Continue with the "
            "orchestrator, or cancel the run?\n\n"
            f"{detail}\n\nThe run's reports have the complete output."
        ),
        cancel_detail=f"the gate failed {attempts} time(s):\n{detail}",
    )


def _rejection_case(sections: str, attempts: int) -> EscalationCase:
    detail = sections[:REPORT_IN_EVENT]
    return EscalationCase(
        origin=EscalationOrigin.IMPLEMENTATION_REVIEWER,
        title="The implementation reviewer keeps rejecting",
        question=(
            f"The implementation reviewer rejected the change {attempts} time(s). "
            "Continue with the orchestrator, or cancel the run?\n\n"
            f"{detail}"
        ),
        cancel_detail=(
            f"the implementation reviewer rejected the change {attempts} time(s):\n{detail}"
        ),
    )
