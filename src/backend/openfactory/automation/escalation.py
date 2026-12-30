"""What the escalation asks the human, and what the answer changes.

Its interrupt names its `origin` — the failing gate's stage label, the
implementation reviewer, the rebase conflicts, the relay that kept delegating
without committing, the orchestrator that tried to commit past an unresolved
conflict, a delegate whose real file changes crossed its role view, or a role
that handed in nothing valid — carrying that
loop's failure feedback. That is deliberately nothing like a clarify's routing:
an escalation parks the whole run on one decision, never one role's session.
The answer is one of the listed choices (buttons in the cockpit; the respond
API refuses anything else), optionally beside a remark, which reaches the next
agent that decides something. What is asked and answered are messages in the
folder of the escalation's step (`human`).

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

from ..agents.base import AgentRole
from ..checks import PRECOMMIT, PREPUSH
from ..messages import Answer, Result, as_text
from ..models import (
    GATE_CANCEL,
    GATE_CONTINUE,
    GATE_RETRY,
    EscalationOrigin,
    ProtocolBreach,
    ViewViolation,
)
from .state import RunState

# How much of a report a question carries.
REPORT_IN_EVENT = 2000

_CANCEL = {GATE_CANCEL: "The run ends. Its work is kept, and its checks can be run again later."}
_ORCHESTRATOR_OR_CANCEL = "Continue with the orchestrator, or cancel the run?"


@dataclass
class EscalationCase:
    origin: EscalationOrigin
    title: str
    # What is asked, and why: the two texts of the `question`.
    question: str
    reason: str
    cancel_detail: str
    topic: str = "limit_reached"
    # What each choice does.
    choices: dict[str, str] = field(
        default_factory=lambda: {
            GATE_CONTINUE: "The orchestrator goes on with all attempts available again.",
            **_CANCEL,
        }
    )


@dataclass
class Findings:
    """What the run is parked on: the results its state names."""

    gate: Result | None = None
    conflict: Result | None = None
    verdict: Result | None = None


def escalation_case(state: RunState, bound: int, found: Findings) -> EscalationCase:
    """Why the run is parked; `bound` is the configured attempt limit."""
    return _broken_rule_case(state, found.conflict) or _loop_case(state, bound, found)


def escalation_payload(case: EscalationCase, gate: Result | None = None) -> dict:
    """What the cockpit needs beside the question itself."""
    payload: dict = {
        "kind": "escalation",
        "destructive": [GATE_CANCEL],
        "title": case.title,
        "origin": str(case.origin),
    }
    if case.origin is EscalationOrigin.QUALITY and gate is not None:
        payload["findings"] = finding_refs(gate)
    return payload


def finding_refs(gate: Result) -> list[dict]:
    """Each distinct finding once, as a grant of exceptions names it."""
    refs = {
        (item.metric, item.file, item.fingerprint): item
        for item in gate.problems
        if item.kind == "quality"
    }
    return [
        {"id": item.id, "rule": rule, "file": file, "fingerprint": fingerprint, "line": item.line}
        for (rule, file, fingerprint), item in refs.items()
    ]


def continue_updates(state: RunState, origin: EscalationOrigin, answer: Answer) -> RunState:
    """The state changes of a Continue (or Retry) answer."""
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
    if answer.accepted_problems:
        # The human excepted findings: run the gates again, with no agent
        # round and the attempts as they were.
        return {
            "gate_result": None,
            "check_stage": None,
            "gate_rerun": True,
            "escalation_return": "rebase",
        }
    if origin is EscalationOrigin.UNAVAILABLE:
        return {
            "gate_result": None,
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


def _again(agent: str) -> dict[str, str]:
    """The choices after a broken rule, which counts no attempt."""
    return {GATE_CONTINUE: f"The {agent} goes on. No attempt was counted.", **_CANCEL}


def _summary(result: Result | None) -> str:
    return "\n".join(result.summary) if result else ""


def _broken_rule_case(state: RunState, conflict: Result | None) -> EscalationCase | None:
    """A role broke a rule; nothing was counted."""
    breach = state.get("protocol_breach")
    if breach is not None:
        return breach_case(breach)
    violation = state.get("view_violation")
    if violation is not None:
        return _violation_case(violation)
    if state.get("conflict_ignored"):
        assert conflict is not None
        return _ignored_conflict_case(conflict)
    return None


def _loop_case(state: RunState, bound: int, found: Findings) -> EscalationCase:
    """A failure loop reached its bound, or the checks could not run."""
    attempts = state.get("attempts") or 0
    if state.get("checks_unavailable") and found.gate is not None:
        return _unavailable_case(state.get("check_stage") == "quality", found.gate)
    if found.gate is not None:
        return _gate_case(state.get("check_stage") or PRECOMMIT, found.gate, attempts)
    if found.verdict is not None:
        return _rejection_case(as_text(found.verdict), attempts)
    if found.conflict is not None:
        return _conflicts_case(found.conflict, attempts)
    return _delegates_case(
        state.get("tester_rounds") or 0, state.get("implementer_rounds") or 0, bound
    )


def breach_case(breach: ProtocolBreach) -> EscalationCase:
    """An agent handed in nothing valid, not even with its second attempt.

    Nothing is guessed and the run never fails.
    """
    role = AgentRole(breach.role).label
    detail = breach.detail[:REPORT_IN_EVENT]
    return EscalationCase(
        origin=EscalationOrigin.PROTOCOL_BREACH,
        title=f"The {role} handed in nothing valid",
        question=f"Continue with the {role}, or cancel the run?",
        reason=(
            f"The {role} handed in nothing valid, not even when it was asked "
            "again. Nothing was guessed and no round was counted.\n\n"
            f"{detail}"
        ),
        cancel_detail=f"the {role} handed in nothing valid:\n{detail}",
        topic="violation",
        choices=_again(role),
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
        question=_ORCHESTRATOR_OR_CANCEL,
        reason=(
            f"The {violation.role} changed files outside its view — "
            "test content and source content must not cross roles. "
            "Nothing was committed and no round was counted. The "
            "orchestrator should direct the offending changes away.\n\n"
            f"Offending paths: {paths}\n\n"
            f"Role bounds ({violation.role}): {bounds}"
        ),
        cancel_detail=f"the {violation.role} changed files outside its view ({paths})",
        topic="violation",
        choices=_again("orchestrator"),
    )


def _conflict_detail(conflict: Result) -> tuple[str, str]:
    """The conflicted paths, and what Git said."""
    paths = [item.file for item in conflict.problems if item.kind == "conflict"]
    return ", ".join(paths) or "(none reported)", _summary(conflict)[:REPORT_IN_EVENT]


def _ignored_conflict_case(conflict: Result) -> EscalationCase:
    paths, output = _conflict_detail(conflict)
    return EscalationCase(
        origin=EscalationOrigin.CONFLICT_IGNORED,
        title="The orchestrator ignored the conflict",
        question=_ORCHESTRATOR_OR_CANCEL,
        reason=(
            "The orchestrator chose to commit while the rebase still has "
            "unresolved conflicts — committing is not available until "
            "they are resolved and the rebase has continued. It should "
            "delegate the resolution.\n\n"
            f"Conflicted paths: {paths}\n\n"
            f"{output}"
        ),
        cancel_detail=(
            "the orchestrator tried to commit past unresolved rebase "
            f"conflicts ({paths}):\n"
            f"{output}"
        ),
        topic="violation",
        choices=_again("orchestrator"),
    )


def _conflicts_case(conflict: Result, attempts: int) -> EscalationCase:
    paths, output = _conflict_detail(conflict)
    return EscalationCase(
        origin=EscalationOrigin.CONFLICTS,
        title="Rebase conflicts keep recurring",
        question=_ORCHESTRATOR_OR_CANCEL,
        reason=(
            f"The rebase stopped with conflicts {attempts} attempt(s).\n\n"
            f"Conflicted paths: {paths}\n\n"
            f"{output}"
        ),
        cancel_detail=f"the rebase conflicted {attempts} time(s):\n{output}",
    )


def _delegates_case(tester: int, implementer: int, bound: int) -> EscalationCase:
    return EscalationCase(
        origin=EscalationOrigin.DELEGATES,
        title="The relay never commits",
        question=_ORCHESTRATOR_OR_CANCEL,
        reason=(
            "The orchestrator has called the tester "
            f"{tester} time(s) and the implementer "
            f"{implementer} time(s) since the last commit — past "
            f"the {bound}-round bound."
        ),
        cancel_detail=(
            f"the orchestrator delegated {tester} tester "
            f"round(s) and {implementer} implementer round(s) "
            "without committing"
        ),
    )


def _unavailable_case(quality: bool, gate: Result) -> EscalationCase:
    """Whoever runs the machine needs the reason itself, not only where it is."""
    subject = "quality gate" if quality else "checks"
    detail = _summary(gate)[-REPORT_IN_EVENT:]
    return EscalationCase(
        origin=EscalationOrigin.UNAVAILABLE,
        title="The quality gate can't run" if quality else "The checks can't start",
        question="Solve the problem below on the machine that runs OpenFactory, then try again.",
        reason=(
            f"Docker could not run the {subject}. The change is safe, and no "
            f"attempt was counted.\n\n{detail}"
        ),
        cancel_detail=f"the checks could not start:\n{detail}",
        topic="unavailable",
        choices={GATE_RETRY: "The checks run again. No attempt is counted.", **_CANCEL},
    )


def _gate_case(stage: str, gate: Result, attempts: int) -> EscalationCase:
    origin = {
        PREPUSH: EscalationOrigin.TESTS,
        "quality": EscalationOrigin.QUALITY,
    }.get(stage, EscalationOrigin.CHECKS)
    detail = _summary(gate)
    return EscalationCase(
        origin=origin,
        title="QA gate keeps failing",
        question=_ORCHESTRATOR_OR_CANCEL,
        reason=(
            f"The agents did not make the {origin} gate pass in "
            f"{attempts} attempt(s).\n\n"
            f"{detail}\n\nThe run's reports have the complete output."
        ),
        cancel_detail=f"the gate failed {attempts} time(s):\n{detail}",
    )


def _rejection_case(sections: str, attempts: int) -> EscalationCase:
    detail = sections[:REPORT_IN_EVENT]
    return EscalationCase(
        origin=EscalationOrigin.IMPLEMENTATION_REVIEWER,
        title="The implementation reviewer keeps rejecting",
        question=_ORCHESTRATOR_OR_CANCEL,
        reason=(
            f"The implementation reviewer rejected the change {attempts} time(s).\n\n{detail}"
        ),
        cancel_detail=(
            f"the implementation reviewer rejected the change {attempts} time(s):\n{detail}"
        ),
    )
