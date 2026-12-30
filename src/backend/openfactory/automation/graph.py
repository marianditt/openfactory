"""The run graph.

    prepare → orchestrator ⇄ {tester, implementer} → commit → rebase → checks → quality → tests → implementation_reviewer → publish → pr_review → merge → done

`quality` is the factory's own gate (ADR 0039): it runs on every project,
and its failures count and escalate like those of the two check stages.

A run begins one of three ways: a typed prompt, a verification-only resume
of a run cancelled at escalation (ADR 0024), or a selected GitHub issue. In
the last case `prepare` pulls the issue's content with the backend-owned
token — the agent has no GitHub access — and that content, not the short
task label, is the agent prompt; the published PR statically carries
`Closes #<n>` so the merge closes the issue. That closing link is workflow
behavior the agent cannot decide away.

`orchestrator` is the single entry point and the hub of the relay: the
initial task or issue, implementation reviewer feedback, failed checks/tests, rebase
conflicts, and every delegate's report-back all arrive here. It runs the
read-only orchestrator, which routes and relays only: its briefs organize,
extract, and sharpen what the prompt, the reports, and the implementation reviewer's
sections already say — requirements, implementation, or tests are never the
hub's to invent; only the interface both delegates build on is. A done round carries a
validated `DelegateDecision` naming one of three routings: a delegate round
for the `tester` or the `implementer` (with the non-empty brief that is
that role's whole round-specific input), or `commit` — the relay's
completion signal, carrying the structured `CommitDecision` (commit
message, version impact, merge-request title and description) that the
automation, never an agent, applies. A brief may name declared test paths
as pointers; only file content crosses no role view. A decision that
cannot satisfy the closed option set gets one correction round in the
same session, then escalates to the human rather than failing the run —
nothing is ever guessed from a malformed line. A `commit` decision while
a rebase conflict is unresolved is never executed — the conflict must be
delegated and the stopped rebase continued first — and instead of failing
the run it escalates to the human at once, uncounted. A question pauses
through `clarify` and the human's answer returns to the orchestrator's
own session; only one question per round is allowed.

A delegate never asks the human. Its question goes to the orchestrator, which
knows the code, and stays open until the asker has its next brief: a `commit`
before that is refused like any other invalid decision. A question the
orchestrator cannot settle it asks the human itself.

Both delegates always report back: `tester` and `implementer` run only
when the orchestrator delegates to them, and every completed round returns
to `orchestrator` carrying a `DelegateResult` — the role, the summary the
agent authored, and the changed paths the factory derived from the
workspace's before/after diff — which is all the orchestrator ever sees of
that round. No agent reports changed files: the node snapshots the
workspace before and after each round (factory furniture and git metadata
excluded), and the derived set is the authority — validated against the
acting role's view, on done rounds and question rounds alike. The
exception to the return is the rebase-conflict loop: a resolution round
ends by continuing the stopped rebase directly (the automation stages the
resolutions), so a conflict can never be bypassed by a commit — a `commit`
decision while a conflict is unresolved is not executed, is not counted,
and escalates to the human on the first violation. `tester` writes the
tests that would falsify a buggy implementation of the brief — before any
implementation exists — at the paths the layout manifest declares as tests.
Its view is the declared test paths and nothing else, so no source crosses
into its session, and every path it changed — derived, never reported —
must match a declared test glob or the run escalates to the human, naming
the path. `implementer` works behind the information barrier: every test
path the layout manifest declares is outside its view — excluded from its
repository listing, denied to its tools, and gated by content, not by path
mentions — and a derived change at one of those paths escalates to the
human just as well. Both delegate views are frozen at `prepare`; the orchestrator's
own listing is the full view, recomputed at every round so it sees the
code base as it stands, including the delegates' changes.

The relay is bounded per role: each finished tester / implementer round, one
that ended with a question included, increments its role's counter, and passing
the same `OPENFACTORY_ATTEMPTS` bound on either counter — above it, on the call past the bound's worth of
rounds — escalates rather than looping forever. The counters reset the
moment the orchestrator chooses `commit` (and when the human chooses
Continue at an escalation).

The single run commit is rebased onto the latest selected base before both
QA gates, so they judge the exact commit that will be published. The
orchestrator's commit message rides the git commit; its merge-request
title and description ride the pull request, beside the recorded version
impact. A stopped rebase sends its conflict report to `orchestrator`,
which delegates resolution to the tester, the implementer, or both in
sequence, asking a human only when the delegation is unclear. Every
automatic loop-back — a conflicted rebase, a failed checks gate, a failed
tests gate, or an implementation reviewer rejection — counts as one attempt on the same
`attempts` counter; a question never does. Once `attempts` is reached
the `escalation` node — a real phase with its own events — raises an
interrupt carrying the loop's `origin` (a gate's stage label, the
implementation reviewer, the conflicts, the relay that never commits, an orchestrator
that tried to commit past an unresolved conflict, a delegate that crossed
its role view, or a role whose decision broke the result protocol) and
its failure feedback, deliberately nothing like a clarify's
`agent`/`return_to` routing, and lets the human continue or cancel —
optionally beside a free-text note that is delivered to the next round.
Continue resets every counter and re-enters `orchestrator`, which
re-delegates from its own session's context; then the amended commit
moves through rebase → checks → tests → implementation_reviewer again. The surgical
Continues (`conflict_ignored`, `view_violation`, `protocol_breach`) clear
only the violation flag, keep the counters, and return to the role that
needs to act. A run
cancelled at that decision can later be
resumed for verification only: the runner re-enters the checkpointed
thread at `rebase` (as if `commit` had just finished) with the attempt
count kept, so the gates and the implementation reviewer re-run against a possibly-fixed
base and either publish or escalate again immediately — never with
another agent fix round. Every node checks for cancellation on entry, so
no separate guard phase is needed; side effects happen before their
interrupt, so resuming never repeats a commit or a push; failure-loop
rounds amend the one run commit.

`implementation_reviewer` runs once both gates have passed: the read-only role, with
the full repository view — its listing recomputed at review time, so it
sees the whole workspace with all changes — judges the run's whole diff
against the task or issue that asked for it and everything the human
answered in the run, whichever agent asked (ADR 0040). Its verdict is
binary. A question pauses through the shared
`clarify` and the answer returns to the implementation reviewer's own session; asking is
never a rejection. A rejection validates whole — a `tester` and an
`implementer` section, each non-empty, not all `none` — and fails the run
loudly otherwise. An unshaped verdict or an all-`none` rejection is a
loop without content, so it stops rather than spinning. Approval
publishes; providers that do not support pull requests stop there, with
nothing to publish, and the human PR review that follows publishing is
`pr_review`.

The agent session itself lives on disk, one instance per (run, agent)
(see `agents.runtime`); the graph state carries only small typed handles,
so restarts, interrupts, and idle waits are harmless.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from ..agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResult,
    AgentResultDone,
    AgentRole,
    AgentRunner,
    AgentSend,
    Blocked,
    ConflictReport,
    DelegateQuestion,
    DelegateResult,
    HumanAnswer,
)
from ..agents.dossier import append_outbox_facts
from ..checks import PRECOMMIT, PREPUSH, SETUP, GateOutcome, GateRunner
from ..config import Settings
from ..connectors.github import GitHubError, issue_number
from ..connectors.repos import GitError, RebaseResult, RepoProvider, get_repo_provider
from ..events import EventRecorder
from ..gate_reports import count_problems, save_round
from ..languages import project_checks, unknown_apps
from ..layout import load_layout, parse_layout
from ..models import (
    GATE_CANCEL,
    GATE_CONTINUE,
    CheckSpec,
    GateRound,
    GateStep,
    InterruptKind,
    InterruptStatus,
    ProtocolBreach,
    ViewViolation,
)
from ..quality import Finding, QualityGate, QualityOutcome, get_quality_gate
from ..quality_exceptions import remaining_findings
from ..steps import StepFolders
from ..store import Store
from ..views import (
    inventory,
    inventory_changes,
    role_view,
)
from .escalation import continue_updates, escalation_case, escalation_payload
from .nodes import (
    RunCancelled,
    choice_and_remark,
    finish_prepare,
    guarded,
    joined_remarks,
    prepare_workspace,
)
from .state import RunState

# Choices offered by the `pr_review` interrupt. Decisions are deterministic
# actions, so the human answers with one of these exact strings — the cockpit
# renders them as buttons and the respond API refuses anything else. The graph
# compares them by equality; free text is never parsed into an action.
PR_REVIEW_APPROVE = "Approve and merge"
PR_REVIEW_REJECT = "Reject and close"
PR_REVIEW_CHOICES = [PR_REVIEW_APPROVE, PR_REVIEW_REJECT]

# Which listed choices perform a destructive action. The cockpit styles
# exactly these as danger buttons — it never guesses from the label text.
PR_REVIEW_DESTRUCTIVE = [PR_REVIEW_REJECT]

# What every implementation review round consumes.
_REVIEWED: RunState = {"answer": None, "question": None, "question_agent": None}


def _gate_passed() -> RunState:
    return {"check_report": None, "check_stage": None, "checks_unavailable": False}


def _protocol_breach(result: AgentDone, detail: str = "") -> RuntimeError:
    """A role-specific loud error for a missing or malformed done payload."""
    payload = result.payload
    summary = (
        payload.summary
        if isinstance(payload, AgentResultDone)
        else str(payload.get("summary") or "")
    ) or result.text or "none"
    if result.agent == AgentRole.ORCHESTRATOR:
        lead = "the orchestrator returned no usable delegate decision"
        contract = (
            "the result protocol requires delegate with role 'tester', "
            "'implementer', or 'commit' — a delegate decision carries a "
            "non-empty brief, and a commit decision carries commit with "
            "message, version ('patch', 'minor', or 'major'), mr_title, "
            "and mr_description"
        )
    elif result.agent == AgentRole.IMPLEMENTATION_REVIEWER:
        lead = "the implementation reviewer returned no usable verdict"
        contract = (
            "the result protocol requires approved true or false and, on a "
            "rejection, feedback with a 'tester' and an 'implementer' "
            "section (the explicit word none when a role has nothing to "
            "address; at least one section must be actionable)"
        )
    elif result.agent == AgentRole.PLAN_REVIEWER:
        lead = "the plan reviewer returned no usable verdict"
        contract = (
            "the result protocol requires status 'done', approved true or false "
            "and, on a rejection, feedback with a non-empty 'planner' text"
        )
    elif result.agent == AgentRole.PLANNER:
        lead = "the planner returned no usable plan proposal"
        contract = "the result protocol requires goal_title, plan, and shaped items"
    else:
        lead = f"the {result.agent} returned no typed done payload"
        contract = "the result protocol requires a shaped OPENFACTORY_RESULT line"
    suffix = f" {detail}" if detail else ""
    return RuntimeError(f"{lead}; {contract} (summary: {summary}){suffix}")


def _validate_done(result: AgentDone) -> AgentResultDone:
    """The role's typed done payload; any missing or malformed shape fails loudly.

    The payload is the model the parser built — except in the one place a
    raw shape is allowed to survive: the test factory's `malformed_result`
    deliberately bypasses the constructor so the graph's loud validation can
    be exercised against exactly the malformed wire data a real model could
    emit.
    """
    payload = result.payload
    if isinstance(payload, dict):
        try:
            payload = AgentResultDone.model_validate(payload)
        except ValidationError as exc:
            raise _protocol_breach(result, str(exc)) from exc
    if payload.agent != result.agent:
        raise _protocol_breach(result)
    if not payload.completed():
        raise _protocol_breach(result)
    return payload


def validated_decision(result: AgentDone) -> AgentResultDone:
    """The role's complete decision, including a reviewer's binary verdict.

    A structured role has a closed set of valid decisions: one of the
    orchestrator's three routes, or a reviewer's approval / shaped
    rejection. Anything else is a protocol breach, never a degraded guess.
    """
    done = _validate_done(result)
    if done.agent in (AgentRole.IMPLEMENTATION_REVIEWER, AgentRole.PLAN_REVIEWER):
        if done.approved is None:
            raise _protocol_breach(result)
        if not done.approved and done.feedback is None:
            raise _protocol_breach(result, "rejected the change without shaped feedback")
    return done


async def send_validated_round(
    runner: AgentRunner,
    emit_fn,
    *,
    steps: StepFolders,
    request: AgentSend,
    judge: Callable[[AgentDone], object] = validated_decision,
) -> tuple[AgentResult, str | None]:
    """One decision round, with a single in-session correction on breach.

    The role keeps its own session and its full context, so a malformed
    line can be corrected without losing the round's input or guessing a
    decision from partial wire data. The correction prompt states the
    exact contract violation and the closed set of valid options; if the
    second round still fails the contract, the caller parks the run on
    the human instead of failing it. `judge` raises on a decision that is
    not valid now.
    """
    result = await runner.send(request=request, emit=emit_fn)
    if not isinstance(result, AgentDone):
        return result, None
    try:
        judge(result)
        return result, None
    except RuntimeError as exc:
        detail = str(exc)
        steps.end_attempt(request.run_id, "invalid_result")
        await emit_fn(
            "log",
            f"Invalid {result.agent.label} decision; requesting correction round",
            {"stream": "system", "phase": str(result.agent)},
        )
        correction = (
            f"{detail}\n\n"
            "Reply with a single valid OPENFACTORY_RESULT line and nothing "
            "else. Choose exactly one of the options in your role contract, "
            "include every required field, close every JSON object, or ask "
            "the human one focused question with a valid question line."
        )
        # The correction rides the next inbox as its own section — never
        # in the human's voice — while a human remark riding in the answer
        # (a surgical Continue) stays beside it, never replaced.
        retried = await runner.send(
            request=request.model_copy(update={"correction": correction}), emit=emit_fn
        )
        if not isinstance(retried, AgentDone):
            return retried, None
        try:
            judge(retried)
        except RuntimeError as breach:
            steps.end_attempt(request.run_id, "invalid_result")
            return retried, str(breach)
        return retried, None


def failed_round(
    failure: AgentFailure, baseline: dict[str, str] | None = None
) -> RunState:
    """End the run, or pause it when only the user can get it going again.

    A pause keeps every input of the round in state, so continuing repeats the
    round as it was. `baseline` is the workspace before the round began: the
    changes a paused round already made still count as its own.
    """
    if failure.status == "error":
        raise RuntimeError(failure.error)
    return {
        "question": failure.error,
        "question_agent": str(failure.agent),
        "blocked": Blocked(retry_at=failure.retry_at, baseline=baseline or {}),
    }


async def _log_layout(emit, run_id: str, layout) -> None:
    if not layout.apps:
        return
    await emit(
        run_id,
        "log",
        "Resolved workspace layout: "
        + ", ".join(f"{app.name} at {app.path}" for app in layout.apps),
        {
            "stream": "system",
            "phase": "prepare",
            "apps": [
                {"name": app.name, "path": app.path, "tests": list(app.tests)}
                for app in layout.apps
            ],
        },
    )


# What a delegate's round leaves in state. `answer` is not its to read: what the
# human said waits there for the orchestrator.
_DELIVERED: RunState = {
    "question": None,
    "question_agent": None,
    "delegate": None,
    "brief": None,
}
# What an orchestrator round that routes nowhere leaves in state.
_UNROUTED: RunState = {"answer": None, **_DELIVERED}


def _judge_routing(state: RunState) -> Callable[[AgentDone], object]:
    """What makes a routing decision valid in this state of the run."""

    def judge(result: AgentDone) -> None:
        decision = validated_decision(result).delegate
        asked = state.get("open_question")
        if asked is not None and decision is not None and decision.role == "commit":
            raise RuntimeError(
                f"the {asked.role}'s question is still open, so nothing can be committed: "
                f"answer it with a brief for the {asked.role}, or ask the human"
            )

    return judge


def _orchestrator_request(state: RunState, checks: list[CheckSpec]) -> AgentSend:
    feedback = state.get("review_feedback")
    return AgentSend(
        task=state.get("issue_text") or state["task"],
        answer=state.get("answer"),
        check_report=state.get("check_report"),
        conflict_report=state.get("conflict_report"),
        delegate_result=state.get("delegate_result"),
        open_question=state.get("open_question"),
        review_feedback=feedback.render() if feedback else None,
        workspace=Path(state["workspace"]),
        run_id=state["run_id"],
        checks=checks,
    )


def _routed_updates(state: RunState, result: AgentDone, decision) -> RunState:
    asked = state.get("open_question")
    return {
        "answer": None,
        "question": None,
        "question_agent": None,
        "delegate": decision,
        "brief": decision.brief,
        # The raw reports and the previous delegate's result were consumed by
        # this round; the session keeps the conversation, and only the brief
        # rides into the next delegate.
        "check_report": None,
        "check_stage": None,
        "review_feedback": None,
        "delegate_result": None,
        # A brief for the asker is the answer to its question.
        "open_question": None if asked and asked.role == decision.role else asked,
        "view_violation": None,
        # `conflict_report` stays in state through the delegate's resolution
        # round: `after_implementer` / `after_tester` use it to route back to
        # `rebase`, which continues the stopped rebase and clears it.
        # Delegates never receive the report — only the brief.
        "summary": result.payload.summary or state.get("summary") or state["task"],
    }


async def _refuse_commit(emit, run_id: str, updates: RunState) -> RunState:
    """Refuse to commit past an unresolved conflict.

    The edge is unavailable while the rebase is stopped. A decision that
    ignores that is not a run failure and never a commit: the round is
    uncounted and the first violation is the human's to judge, with the
    conflict still in place for the orchestrator to delegate properly.
    """
    await emit(
        run_id,
        "phase.finished",
        "Commit refused: unresolved rebase conflict",
        {"phase": "orchestrator", "status": "conflict_ignored", "delegate": "commit"},
    )
    return {**updates, "delegate": None, "brief": None, "conflict_ignored": True}


async def _emit_routed(emit, run_id: str, decision) -> None:
    data = {"phase": "orchestrator", "status": "done", "delegate": decision.role}
    if decision.brief:
        data["brief"] = decision.brief
    if decision.commit:
        data["commit"] = decision.commit.model_dump(mode="json")
    await emit(run_id, "phase.finished", "Routed to " + decision.role, data)


def _delegate_request(
    state: RunState, before: dict[str, str], checks: list[CheckSpec] | None = None
) -> AgentSend:
    """A delegate's round: its brief, and what an interrupted attempt changed."""
    workspace = Path(state["workspace"])
    extra = {} if checks is None else {"checks": checks}
    return AgentSend(
        task=state.get("issue_text") or state["task"],
        brief=state.get("brief"),
        workspace=workspace,
        run_id=state["run_id"],
        unfinished=inventory_changes(before, inventory(workspace)),
        **extra,
    )


def _derived_changes(workspace: Path, role: AgentRole, before: dict[str, str]) -> list[str]:
    """What a delegate's round changed, also recorded in its outbox.

    The agent never reports changed files itself (ADR 0033).
    """
    changed = inventory_changes(before, inventory(workspace))
    append_outbox_facts(workspace, str(role), "Changed files (derived by the factory)", changed)
    return changed


async def _refuse_outside_view(
    emit, state: RunState, role: AgentRole, changed: list[str]
) -> RunState | None:
    """The barrier's backstop on real file changes; None when all are allowed.

    A change outside the role's view is never accepted: the round is uncounted
    and escalates to the human at once.
    """
    # Parse-only, never the full validation: `prepare` already judged the tree,
    # and this re-read happens while the run itself is changing it.
    offenders, bounds = _view_offenders(Path(state["workspace"]), role, changed)
    if not offenders:
        return None
    await emit(
        state["run_id"],
        "phase.finished",
        f"Changes refused: outside {role} view",
        {"phase": str(role), "status": "view_violation", "offenders": offenders},
    )
    return {
        **_DELIVERED,
        "view_violation": ViewViolation(
            role=str(role), offenders=offenders, bounds=list(bounds)
        ),
    }


def _counted(state: RunState, role: AgentRole) -> RunState:
    """One more round of this delegate since the last commit decision.

    The count is reset by the orchestrator's commit decision (or a human
    Continue).
    """
    counter = f"{role}_rounds"
    return {counter: (state.get(counter) or 0) + 1}


def _delegate_report(
    state: RunState, role: AgentRole, summary: str, changed: list[str]
) -> RunState:
    """The round's report-back and its count.

    The role, the summary and the derived paths are all the orchestrator sees
    of a round — the session's conversation never crosses roles.
    """
    return {
        "delegate_result": DelegateResult(role=role, summary=summary, changed_files=changed),
        **_counted(state, role),
    }


async def _delegate_asked(
    emit, state: RunState, result: AgentQuestion, changed: list[str]
) -> RunState:
    """A delegate's question: the orchestrator's to answer, never the human's."""
    await emit(
        state["run_id"],
        "phase.finished",
        "Asked the orchestrator",
        {"phase": str(result.agent), "status": "question", "question": result.question},
    )
    asked = DelegateQuestion(
        role=result.agent, question=result.question, changed_files=changed
    )
    return {**_DELIVERED, "open_question": asked, **_counted(state, result.agent)}


async def _tests_ready(
    emit, state: RunState, done: AgentResultDone, changed: list[str]
) -> RunState:
    await emit(
        state["run_id"],
        "phase.finished",
        "Tests ready",
        {
            "phase": "tester",
            "status": "done",
            "tests": changed,
            **({"summary": done.summary} if done.summary else {}),
        },
    )
    summary = done.summary or "the tests are ready"
    return {**_DELIVERED, **_delegate_report(state, AgentRole.TESTER, summary, changed)}


async def _implemented(
    emit, state: RunState, done: AgentResultDone, changed: list[str]
) -> RunState:
    data = {"phase": "implementer", "status": "done"}
    if done.summary:
        data["summary"] = done.summary
    await emit(state["run_id"], "phase.finished", "Implementation ready", data)
    summary = done.summary or "the change is implemented"
    return {
        **_DELIVERED,
        **_delegate_report(state, AgentRole.IMPLEMENTER, summary, changed),
        "summary": done.summary or state.get("summary") or "Change implemented",
    }


@dataclass
class GraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    agent: AgentRunner
    # The read-only orchestrator whose validated decisions and briefs drive
    # every round; one persistent session per (run, agent), like every role.
    orchestrator: AgentRunner
    # The tester whose falsifying tests are written from the orchestrator's
    # brief, before any implementation exists; one persistent session per
    # (run, agent), like every role.
    tester: AgentRunner
    # The read-only implementation reviewer that judges the run's diff against the
    # authoritative prompt once both gates pass, and whose structured
    # rejections re-enter the orchestrator; one persistent session per
    # (run, agent), like every role.
    implementation_reviewer: AgentRunner
    gate: GateRunner
    # The factory's own gate between checks and tests; the settings' one
    # when none is given.
    quality_gate: QualityGate | None = None


def _save_quality(workspace: Path, outcome: QualityOutcome) -> GateRound:
    """Keep the quality findings, split by the role whose view holds each file.

    The orchestrator briefs one role from one file, so neither a test path
    nor its content reaches the implementer, and no source reaches the tester.
    """
    if outcome.unavailable:
        step = GateStep(name="analyzers", passed=False)
        return save_round(workspace, "quality", [(step, outcome.report)], unavailable=True)
    view = role_view(AgentRole.TESTER, parse_layout(workspace))
    steps = []
    for name, owned in (("test-files", True), ("source-files", False)):
        findings = [f for f in outcome.findings if (view.owns(f.file) is not None) is owned]
        step = GateStep(name=name, passed=not findings, findings=len(findings))
        steps.append((step, QualityOutcome(findings).report or "No findings."))
    return save_round(workspace, "quality", steps)


def _count_round(state: RunState, report: GateRound) -> RunState:
    """Count a failed gate round as an attempt, unless it made progress.

    Progress is fewer problems than this gate has ever had in this run, so it
    ends by itself: at some point nothing is left, or nothing gets better.
    """
    fewest = state.get("fewest_problems") or {}
    problems = count_problems(report)
    progress = problems < fewest.get(report.gate, 0)
    attempts = state.get("attempts") or 0
    return {
        "attempts": attempts if progress or state.get("gate_rerun") else attempts + 1,
        "fewest_problems": {
            **fewest,
            report.gate: min(problems, fewest.get(report.gate, problems)),
        },
    }


def _save_checks(workspace: Path, phase: str, outcome: GateOutcome) -> GateRound:
    return save_round(
        workspace,
        phase,
        _check_steps(outcome),
        unavailable=outcome.unavailable,
        junit={result.name: result.junit for result in outcome.results},
    )


def _check_steps(outcome: GateOutcome) -> list[tuple[GateStep, str]]:
    return [
        (
            GateStep(
                name=result.name,
                command=result.command,
                passed=result.passed,
                exit_code=result.exit_code,
                seconds=result.seconds,
                tests=result.tests,
            ),
            result.output,
        )
        for result in outcome.results
    ]


async def _apply_exceptions(
    store: Store, state: RunState, outcome: QualityOutcome
) -> QualityOutcome:
    """The outcome without what the human excepted, recording how many that were."""
    findings = outcome.findings
    if findings:
        exceptions = await store.list_quality_exceptions(state.get("repo") or "")
        findings = remaining_findings(findings, exceptions)
    await store.update_run(
        state["run_id"], excepted_findings=len(outcome.findings) - len(findings)
    )
    return QualityOutcome(findings, unavailable=outcome.unavailable, error=outcome.error)


def _finding_refs(findings: list[Finding]) -> list[dict]:
    """Each distinct finding once, as a grant of exceptions names it."""
    refs = {(item.rule, item.file, item.fingerprint): item.line for item in findings}
    return [
        {"rule": rule, "file": file, "fingerprint": fingerprint, "line": line}
        for (rule, file, fingerprint), line in refs.items()
    ]


def _round_start(state: RunState, workspace: Path) -> dict[str, str]:
    """The workspace before this round, also when a pause interrupted it."""
    blocked = state.get("blocked")
    return (blocked.baseline if blocked else None) or inventory(workspace)


async def wait_until_unblocked(store: Store, state: RunState, blocked: Blocked) -> str | None:
    """Park the run until the user continues it; the round then repeats.

    Returns the remark the user added.
    """
    run_id = state["run_id"]
    decision = interrupt(
        {
            "kind": "blocked",
            "title": "Waiting for an AI account",
            "question": state["question"],
            "agent": state["question_agent"],
            "retry_at": blocked.retry_at.isoformat() if blocked.retry_at else None,
            "choices": [GATE_CONTINUE, GATE_CANCEL],
            "destructive": [GATE_CANCEL],
        }
    )
    choice, remark = choice_and_remark(decision)
    if choice == GATE_CANCEL:
        await store.request_cancel(run_id)
        raise RunCancelled("cancelled by user while waiting for an AI account")
    return remark


def _view_offenders(
    workspace: Path, role: AgentRole, changed: list[str]
) -> tuple[list[str], tuple[str, ...]]:
    """The changed paths outside one delegate's view, and the view's bounds.

    The declared test globs decide both sides of the barrier from the one
    registry: every path the tester changed must match one, and no path
    the implementer changed may. The offenders are real file changes —
    derived from the workspace, never reported by the agent.
    """
    view = role_view(role, parse_layout(workspace))
    offenders = [path for path in changed if view.owns(path) is None]
    bounds = view.include if role == AgentRole.TESTER else view.deny
    return offenders, bounds


def _pr_body(state: RunState) -> str:
    """The PR body the workflow writes — the agent never authors it.

    The orchestrator's commit decision supplies the merge request's
    description and its version impact; the issue-driven closing reference
    and the factory's signature are workflow behavior no agent choice can
    drop. A legacy checkpoint without a commit decision falls back to the
    run summary, as the body always did.
    """
    decision = state.get("commit_decision")
    parts: list[str] = []
    if decision:
        parts.append(decision.mr_description)
        parts.append(f"Version impact: {decision.version}")
    elif state.get("summary"):
        parts.append(str(state["summary"]))
    number = issue_number(state.get("issue"))
    if number:
        parts.append(f"Closes #{number}")
    parts.append("_Generated by OpenFactory._")
    return "\n\n".join(parts)


async def _human_answers(store: Store, run_id: str) -> list[HumanAnswer]:
    """Everything the human told this run's agents, oldest first.

    That is every answered clarification and every remark beside a
    decision an agent works on after: both can decide what the change has to do.
    """
    answers = []
    for item in reversed(await store.list_interrupts(run_id, InterruptStatus.ANSWERED)):
        if item.kind is InterruptKind.CLARIFY:
            asker, answer = AgentRole(item.payload["agent"]).label, item.response
        elif item.kind in (InterruptKind.ESCALATION, InterruptKind.BLOCKED):
            asker, answer = "factory", item.prompt
        else:
            continue
        if answer:
            answers.append(
                HumanAnswer(asker=asker, question=item.body or item.title, answer=answer)
            )
    return answers


def _agent_round(fn):
    """A round that ends without pausing leaves no pause behind."""

    @functools.wraps(fn)
    async def node(self, state: RunState) -> RunState:
        return {"blocked": None, "gate_rerun": False, **await fn(self, state)}

    return node


class _Nodes:
    """The graph's nodes and routes, around the dependencies they share."""

    def __init__(self, deps: GraphDeps) -> None:
        self.deps = deps
        self.settings = deps.settings
        self.store = deps.store
        self.recorder = deps.recorder
        self.quality_gate = deps.quality_gate or get_quality_gate(deps.settings)

    async def emit(
        self, run_id: str, type: str, message: str | None = None, data: dict | None = None
    ):
        return await self.recorder.emit(run_id, type, message=message, data=data or {})

    def provider_for(self, state: RunState) -> RepoProvider:
        return get_repo_provider(self.settings, state.get("repo"))

    async def prepare(self, state: RunState) -> RunState:
        run_id = state["run_id"]
        provider = self.provider_for(state)
        workspace, base_sha = await prepare_workspace(
            self.settings, self.emit, state, provider
        )
        # The layout contract: the root `apps:` registry of the workspace's
        # openfactory.yaml is the one place that decides which paths are
        # source and which are test. It is loaded and validated here —
        # before any agent sees the workspace — so a missing app or an
        # unmapped path fails the run with the app path and the offending
        # glob, never as a surprise mid-run. The plan workflow skips this
        # gate: it files issues, it never judges the tree.
        await _log_layout(self.emit, run_id, load_layout(workspace))
        # The issue entry point: the workflow — never the agent — pulls the
        # selected issue with the backend-owned token, and the content becomes
        # the agent prompt. Only text crosses toward the session, and a
        # provider that cannot resolve the reference fails the run here
        # instead of silently downgrading it to the short task label.
        issue_text = None
        if state.get("issue"):
            issue_text = await provider.issue_content(state.get("repo"), state.get("issue"))
            await self.emit(
                run_id,
                "log",
                "Loaded selected issue as prompt",
                {"stream": "system", "phase": "prepare", "issue": state.get("issue")},
            )
        updates: RunState = {
            "workspace": str(workspace),
            "base_sha": base_sha,
            "issue_text": issue_text,
        }
        return await finish_prepare(self.store, self.emit, run_id, updates, provider)

    @_agent_round
    async def orchestrator(self, state: RunState) -> RunState:
        """One orchestrator round: a question, or a validated routing decision.

        Every failure loop and every entry point arrives here: the initial
        task, a failed gate's raw report, an implementation reviewer's rejection sections,
        or a stopped rebase's conflict report — plus, after every delegate
        round, that delegate's report-back. The orchestrator alone sees
        those raw inputs and the previous delegate's result; on a done
        round the validated decision replaces them in state, so only the
        brief crosses into the chosen delegate's session, and only the
        structured commit instruction crosses toward `commit`. Its listing
        is the full view, recomputed from the live workspace every round,
        so it sees the code base as it stands — including the tester's and
        the implementer's changes. An unshaped decision gets one correction
        round in this same session, then escalates to the human rather than
        failing the run; a `commit` decision while a rebase conflict is
        unresolved is never executed — the round is uncounted and escalates
        to the human at once.
        """
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Routing round", {"phase": "orchestrator"})
        result, breach = await send_validated_round(
            self.deps.orchestrator,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=_orchestrator_request(state, project_checks(Path(state["workspace"]))),
            judge=_judge_routing(state),
        )
        if breach is not None:
            # Neither round produced a decision from the closed set. No
            # delegate is selected and no decision is guessed: the human
            # gets the contract violation and decides whether to continue
            # with the orchestrator or cancel. Nothing is counted.
            return {
                **_UNROUTED,
                "protocol_breach": ProtocolBreach(role="orchestrator", detail=breach),
            }
        if isinstance(result, AgentFailure):
            return failed_round(result)
        if isinstance(result, AgentQuestion):
            asked = await self._waiting(
                run_id, "orchestrator", AgentRole.ORCHESTRATOR, result.question
            )
            return {**_UNROUTED, **asked}

        assert isinstance(result, AgentDone)
        return await self._route(state, result)

    async def _waiting(
        self, run_id: str, phase: str, role: AgentRole, question: str
    ) -> RunState:
        """Close a phase on a role's question."""
        await self.emit(
            run_id,
            "phase.finished",
            "Waiting for clarification",
            {"phase": phase, "status": "question"},
        )
        return {"question": question, "question_agent": str(role)}

    async def _route(self, state: RunState, result: AgentDone) -> RunState:
        """Apply the orchestrator's validated decision."""
        run_id = state["run_id"]
        decision = validated_decision(result).delegate
        assert decision is not None
        updates = _routed_updates(state, result, decision)
        if decision.role == "commit":
            assert decision.commit is not None
            if state.get("conflict_report"):
                return await _refuse_commit(self.emit, run_id, updates)
            # The relay's completion signal: the per-role delegate counters
            # measured rounds since the last commit, so they reset here —
            # the next cycle starts its own count.
            updates["commit_decision"] = decision.commit
            updates["tester_rounds"] = 0
            updates["implementer_rounds"] = 0
        await _emit_routed(self.emit, run_id, decision)
        return updates

    @_agent_round
    async def write_tests(self, state: RunState) -> RunState:
        """One testing round: a question, or the falsifying tests.

        The tester writes the tests that would falsify a buggy implementation
        of the orchestrator's brief — before any implementation exists, from
        that brief alone, at the paths the layout manifest declares as tests.
        Its context is frozen at `prepare` and carries only those paths.
        A question goes to the orchestrator, whose next brief answers it in
        this same session. The round's changed files are never the agent's
        to report: the node diffs the workspace before and after the round,
        validates every derived change against the declared test globs — a
        path outside them is never accepted and escalates to the human at
        once, with nothing counted, naming it — and a round that only asks
        is guarded the same way, so a rogue write before the question cannot
        slip through unattributed. Every round reports
        back to the orchestrator: its summary — the context the hub and any
        follow-up round need — beside the derived changed paths.
        """
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Writing tests", {"phase": "tester"})
        workspace = Path(state["workspace"])
        before = _round_start(state, workspace)
        result = await self.deps.tester.send(
            request=_delegate_request(state, before, project_checks(workspace)),
            emit=functools.partial(self.emit, run_id),
        )
        if isinstance(result, AgentFailure):
            return failed_round(result, before)
        changed = _derived_changes(workspace, AgentRole.TESTER, before)
        if refused := await _refuse_outside_view(self.emit, state, AgentRole.TESTER, changed):
            return refused
        if isinstance(result, AgentQuestion):
            return await _delegate_asked(self.emit, state, result, changed)
        return await _tests_ready(self.emit, state, _validate_done(result), changed)

    async def clarify(self, state: RunState) -> RunState:
        """Relay one role's question to the human, tagged for its return.

        The payload names who asked (`agent`) and where the answer returns
        (`return_to`) — the same value, since every agent node is named for
        its role — so the cockpit can say whose session the human is talking
        to; the routing itself reads `question_agent`, which the checkpoint
        carries across the pause.
        """
        question = state.get("question")
        if not question:
            return {"answer": None}
        run_id = state["run_id"]
        asker = str(state.get("question_agent") or AgentRole.IMPLEMENTER)
        if blocked := state.get("blocked"):
            remark = await wait_until_unblocked(self.store, state, blocked)
            return {"question": None, "answer": joined_remarks(state.get("answer"), remark)}
        await self.emit(run_id, "phase.started", "Clarification needed", {"phase": "clarify"})
        answer = interrupt(
            {
                "kind": "clarify",
                "title": f"The {AgentRole(asker).label} needs a clarification",
                "question": question,
                "agent": asker,
                "return_to": asker,
            }
        )
        await self.emit(run_id, "phase.finished", "Clarified", {"phase": "clarify"})
        return {"answer": str(answer)}

    @_agent_round
    async def implementer(self, state: RunState) -> RunState:
        """One implementing round: a question, or the code change.

        The implementer codes from the orchestrator's relayed brief alone,
        behind the information barrier: every declared test path is outside
        its view. Like the tester, the round's changed files are never the
        agent's to report — the node diffs the workspace before and after
        the round, and a derived change at a declared test path (or any
        path outside the implementer's view) is never accepted and
        escalates to the human at once, with nothing counted; a round
        that only asks the orchestrator is guarded the same way. Every round reports
        back to the orchestrator — its summary, the context the hub and
        any follow-up round need, beside the derived changed paths — and
        the round always returns there so the orchestrator can decide what
        happens next.
        """
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Implementing", {"phase": "implementer"})
        workspace = Path(state["workspace"])
        before = _round_start(state, workspace)
        result = await self.deps.agent.send(
            request=_delegate_request(state, before),
            emit=functools.partial(self.emit, run_id),
        )
        if isinstance(result, AgentFailure):
            return failed_round(result, before)
        changed = _derived_changes(workspace, AgentRole.IMPLEMENTER, before)
        if refused := await _refuse_outside_view(self.emit, state, AgentRole.IMPLEMENTER, changed):
            return refused
        if isinstance(result, AgentQuestion):
            return await _delegate_asked(self.emit, state, result, changed)
        return await _implemented(self.emit, state, _validate_done(result), changed)

    @staticmethod
    def _conflict_report_of(result: RebaseResult) -> ConflictReport:
        return ConflictReport(
            base_branch=result.base_branch,
            base_sha=result.base_sha,
            head_sha=result.head_sha,
            conflicts=list(result.conflicts),
            output=result.output,
        )

    async def rebase(self, state: RunState) -> RunState:
        """Move the one run commit onto the latest base before the gates.

        Runs immediately after `commit`, always: the quality gate judges every
        project, with or without checks. A stopped rebase hands
        its typed conflict report to `orchestrator`, which delegates resolution to the tester, the implementer, or both;
        each resolution round returns here to continue the rebase. A conflict
        is one automatic attempt on the shared `attempts` counter.
        """
        workspace = Path(state["workspace"])
        provider = self.provider_for(state)
        report = (
            await provider.continue_rebase(workspace, state.get("repo"))
            if state.get("conflict_report")
            else await provider.rebase(workspace, state.get("repo"))
        )
        if report.status == "conflict":
            return await self._rebase_stopped(state, report)
        return await self._rebase_landed(state, provider, report)

    async def _rebase_stopped(self, state: RunState, report: RebaseResult) -> RunState:
        attempts = (state.get("attempts") or 0) + 1
        await self.emit(
            state["run_id"],
            "log",
            f"Rebase onto {report.base_branch or 'latest base'} stopped with "
            f"{len(report.conflicts)} conflict(s); delegating resolution "
            f"(attempt {attempts} of {self.settings.attempts})",
            {
                "stream": "system",
                "phase": "rebase",
                "conflicts": list(report.conflicts),
                "attempt": attempts,
            },
        )
        return {
            "conflict_report": self._conflict_report_of(report),
            "attempts": attempts,
        }

    async def _rebase_landed(
        self, state: RunState, provider: RepoProvider, report: RebaseResult
    ) -> RunState:
        run_id = state["run_id"]
        phase = "rebase"
        pending = state.get("conflict_report")
        updates = await self._persist_move(state, provider, report)
        updates["conflict_report"] = None
        if not pending:
            await self.emit(
                run_id, "phase.started", "Rebasing onto latest base", {"phase": phase}
            )
        if report.status == "noop":
            message = "Already on latest base"
        elif pending:
            message = "Resolved rebase conflicts"
        elif report.status == "complete":
            message = "Rebased onto latest base"
        else:
            message = f"Rebase finished ({report.status})"
        await self.emit(
            run_id,
            "phase.finished",
            message,
            {
                "phase": phase,
                "status": report.status,
                "base_sha": (updates.get("base_sha") or state.get("base_sha")),
                "head_sha": report.head_sha,
            },
        )
        return updates

    async def _persist_move(
        self, state: RunState, provider: RepoProvider, result: RebaseResult
    ) -> RunState:
        """Record a landed move: refreshed base, rewritten commit, diff metadata.

        A landed rebase reports the base it moved onto and where the run
        branch now sits. The refreshed `base_sha` is what every later diff —
        the commit's, the API's — is computed from, so it is persisted to the
        store right away. Since the rebase runs after `commit`, it always
        rewrites the run commit: the stale `commit_sha` is replaced and the
        committed diff metadata is recomputed against the moved base, so
        nothing recorded about the run points at a commit that no longer
        exists.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        base = result.base_sha
        head = result.head_sha
        old_base = state.get("base_sha")
        old_commit = state.get("commit_sha")
        base_moved = bool(base and base != old_base)
        rewritten = bool(old_commit and head and head != old_commit)
        if not base_moved and not rewritten:
            return {}
        updates: RunState = {}
        store_fields: dict = {}
        if base_moved:
            updates["base_sha"] = base
            store_fields["base_sha"] = base
        if rewritten:
            updates["commit_sha"] = head
            store_fields["commit_sha"] = head
            _, files = await provider.diff(workspace, base or old_base)
            updates["changed_files"] = files
        await self.store.update_run(run_id, **store_fields)
        # No log line here: the phase's finish reports the move with its SHAs.
        return updates

    async def _repo_touched(self, state: RunState, provider: RepoProvider) -> bool:
        """Whether the run changed the repository, committed or not.

        Determined statically (no agent), against the recorded base.
        """
        workspace = Path(state["workspace"])
        _, committed = await provider.diff(workspace, state.get("base_sha"))
        has_uncommitted = getattr(provider, "has_uncommitted_changes", None)
        dirty = True if has_uncommitted is None else await has_uncommitted(workspace)
        return bool(committed or dirty)

    async def quality(self, state: RunState) -> RunState:
        """The factory's gate: complexity and duplication, on every project.

        A failure counts as one attempt and loops back like the other gates.
        Analyzers that cannot answer go to the human, uncounted.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        if not await self._repo_touched(state, self.provider_for(state)):
            await self.store.update_run(run_id, excepted_findings=0)
            await self.emit(
                run_id,
                "phase.finished",
                "Quality skipped: no repository changes",
                {"phase": "quality", "skipped": True, "reason": "repo_not_touched"},
            )
            return _gate_passed()

        await self.emit(run_id, "phase.started", "Checking code quality", {"phase": "quality"})
        outcome = await self.quality_gate.run(
            workspace, run_id=run_id, emit=functools.partial(self.emit, run_id)
        )
        outcome = await _apply_exceptions(self.store, state, outcome)
        report = _save_quality(workspace, outcome)
        if outcome.passed:
            await self.emit(
                run_id,
                "phase.finished",
                "Quality passed",
                {"phase": "quality", "passed": True, "failed": [], "report": report.id},
            )
            return _gate_passed()
        return await self._quality_failed(state, outcome, report)

    async def _quality_failed(
        self, state: RunState, outcome: QualityOutcome, report: GateRound
    ) -> RunState:
        run_id = state["run_id"]
        counted = {} if outcome.unavailable else _count_round(state, report)
        attempts = counted.get("attempts", state.get("attempts") or 0)
        await self.emit(
            run_id,
            "phase.finished",
            "Quality gate could not run" if outcome.unavailable else "Quality failed",
            {
                "phase": "quality",
                "passed": False,
                "failed": ["quality"],
                "attempts": attempts,
                "report": report.id,
                "findings": len(outcome.findings),
                "unavailable": outcome.unavailable,
            },
        )
        return {
            "check_report": report.id,
            "check_stage": "quality",
            "checks_unavailable": outcome.unavailable,
            **counted,
            "quality_findings": _finding_refs(outcome.findings),
        }

    async def _gate(self, state: RunState, phase: str, stage: str) -> RunState:
        """Run one QA gate; on failure count it and loop back to orchestrator.

        Both gates run after the single post-commit rebase, so the work has
        already moved onto the latest base before any check executes. Stages
        with no checks stay skipped. A failed round without progress increments
        the count; only the human's Continue resets it. Checks that Docker
        cannot run are not the agents' failure: they go to the human, uncounted.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        if stage == PRECOMMIT:
            await self._warn_of_unknown_apps(run_id, workspace)
        found = project_checks(workspace)
        names = [spec.name for spec in found if spec.stage == stage]
        if not names:
            return await self._no_checks(run_id, phase)

        if not await self._repo_touched(state, self.provider_for(state)):
            await self.emit(
                run_id,
                "phase.finished",
                "Checks skipped: no repository changes",
                {"phase": phase, "skipped": True, "reason": "repo_not_touched"},
            )
            return _gate_passed()

        label = "checks" if stage == PRECOMMIT else "tests"
        await self.emit(
            run_id,
            "phase.started",
            f"Running {label} ({len(names)})",
            {"phase": phase, "checks": names, "stage": stage},
        )

        outcome = await self.deps.gate.run(
            workspace,
            [spec for spec in found if spec.stage in (SETUP, stage)],
            run_id=run_id,
            emit=functools.partial(self.emit, run_id),
        )
        report = _save_checks(workspace, phase, outcome)
        if outcome.passed:
            await self.emit(
                run_id,
                "phase.finished",
                "Checks passed",
                {"phase": phase, "passed": True, "failed": [], "report": report.id},
            )
            return _gate_passed()
        return await self._gate_failed(state, stage, outcome, report)

    async def _warn_of_unknown_apps(self, run_id: str, workspace: Path) -> None:
        """Say which apps nothing can check, instead of passing them in silence."""
        for app in unknown_apps(workspace):
            await self.emit(
                run_id,
                "log",
                f"No checks for {app}: OpenFactory found no project file it knows",
                {"stream": "system", "phase": "checks", "app": app},
            )

    async def _no_checks(self, run_id: str, phase: str) -> RunState:
        await self.emit(
            run_id, "phase.started", "Checks skipped", {"phase": phase, "skipped": True}
        )
        await self.emit(
            run_id,
            "phase.finished",
            "No checks found",
            {"phase": phase, "skipped": True},
        )
        return _gate_passed()

    async def _gate_failed(
        self, state: RunState, stage: str, outcome: GateOutcome, report: GateRound
    ) -> RunState:
        run_id = state["run_id"]
        failed = [result.name for result in outcome.failures]
        counted = {} if outcome.unavailable else _count_round(state, report)
        attempts = counted.get("attempts", state.get("attempts") or 0)
        await self.emit(
            run_id,
            "phase.finished",
            "Checks could not start" if outcome.unavailable else "Checks failed",
            {
                "phase": report.gate,
                "passed": False,
                "failed": failed,
                "attempts": attempts,
                "report": report.id,
            },
        )
        # A failing gate loops back to the orchestrator, which reads the round's
        # files. State names the round and never carries its content.
        return {
            "check_report": report.id,
            # The stage, not the phase name: escalation uses it to name the
            # failing gate in its origin.
            "check_stage": stage,
            "checks_unavailable": outcome.unavailable,
            **counted,
        }

    async def checks(self, state: RunState) -> RunState:
        return await self._gate(state, "checks", PRECOMMIT)

    async def tests(self, state: RunState) -> RunState:
        return await self._gate(state, "tests", PREPUSH)

    @_agent_round
    async def implementation_reviewer(self, state: RunState) -> RunState:
        """One implementation reviewer round: a question, or the binary verdict.

        The implementation reviewer is read-only, with the full repository view — its
        listing recomputed at review time, so it sees the whole workspace
        with all changes — and judges the run's diff against the
        authoritative prompt — the task or issue, as amended by everything
        the human answered in this run, whichever agent asked. No brief or
        report enters its session. A question
        pauses through `clarify` and the answer returns to this same session;
        asking is never a rejection. A done round is binary: approval
        publishes, and a rejection validates whole — both delegate sections
        present, at least one actionable — before re-entering `orchestrator`,
        counting as one attempt on the shared counter. An unshaped verdict
        gets one correction round in this same session, then escalates to
        the human rather than failing the run.
        """
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Agent review", {"phase": "implementation_reviewer"})
        result, breach = await self._send_review(state)
        if isinstance(result, AgentFailure):
            return failed_round(result)
        if breach is not None:
            return {
                **_REVIEWED,
                "protocol_breach": ProtocolBreach(role="implementation_reviewer", detail=breach),
            }
        if isinstance(result, AgentQuestion):
            asked = await self._waiting(
                run_id,
                "implementation_reviewer",
                AgentRole.IMPLEMENTATION_REVIEWER,
                result.question,
            )
            return {"answer": None, **asked}

        assert isinstance(result, AgentDone)
        done = validated_decision(result)
        if done.approved:
            await self.emit(
                run_id,
                "phase.finished",
                "Approved",
                {"phase": "implementation_reviewer", "approved": True},
            )
            return {**_REVIEWED, "review_approved": True, "review_feedback": None}

        assert done.feedback is not None
        return await self._reject_review(state, done.feedback)

    async def _send_review(self, state: RunState) -> tuple[AgentResult, str | None]:
        run_id = state["run_id"]
        diff, _files = await self.provider_for(state).diff(
            Path(state["workspace"]), state.get("base_sha")
        )
        return await send_validated_round(
            self.deps.implementation_reviewer,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=AgentSend(
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                diff=diff,
                human_answers=await _human_answers(self.store, run_id),
                workspace=Path(state["workspace"]),
                run_id=run_id,
                checks=project_checks(Path(state["workspace"])),
            ),
        )

    async def _reject_review(self, state: RunState, feedback) -> RunState:
        run_id = state["run_id"]
        attempts = (state.get("attempts") or 0) + 1
        await self.emit(
            run_id,
            "phase.finished",
            "Rejected",
            {
                "phase": "implementation_reviewer",
                "approved": False,
                "feedback": feedback.model_dump(),
                "attempts": attempts,
            },
        )
        return {
            **_REVIEWED,
            "review_approved": False,
            "review_feedback": feedback,
            # A rejection is one automatic attempt on the same counter as
            # the gates and rebase conflicts; the escalation bound covers all.
            "attempts": attempts,
        }

    async def escalation(self, state: RunState) -> RunState:
        """A failure loop reached its bound, or a role broke a rule: the
        human decides. A real phase with its own events; what it asks and
        what the answer changes live in `escalation`.
        """
        run_id = state["run_id"]
        case = escalation_case(state, self.settings.attempts)
        origin = str(case.origin)
        await self.emit(
            run_id,
            "phase.started",
            "Waiting for a decision",
            {"phase": "escalation", "origin": origin},
        )
        answer = interrupt(escalation_payload(state, case))
        choice, remark = choice_and_remark(answer)
        if choice == GATE_CANCEL:
            raise RunCancelled(
                f"cancelled by user at the {origin} escalation: {case.cancel_detail}"
            )
        await self.emit(
            run_id,
            "phase.finished",
            "Continuing",
            {
                "phase": "escalation",
                "decision": choice,
                "origin": origin,
            },
        )
        return continue_updates(state, case.origin, answer, remark)

    async def commit(self, state: RunState) -> RunState:
        """Commit the relay's work — the tester's and the implementer's files.

        Reached only through the orchestrator's `commit` decision, whose
        structured `CommitDecision` the automation applies: its message
        rides the git commit (a fix cycle amends the single run commit
        with a fresh message), and its version impact is recorded here.
        The merge-request title and description ride on to `publish`.
        """
        run_id = state["run_id"]
        amend = bool(state.get("commit_sha"))
        decision = state.get("commit_decision")
        message = decision.message if decision else f"OpenFactory: {state['task'][:60]}"
        await self.emit(
            run_id,
            "phase.started",
            "Amending" if amend else "Committing",
            {
                "phase": "commit",
                "amend": amend,
                **({"version": decision.version} if decision else {}),
            },
        )
        workspace = Path(state["workspace"])
        provider = self.provider_for(state)
        branch, sha = await provider.commit(workspace, message, amend=amend)
        diff, files = await provider.diff(workspace, state.get("base_sha"))
        await self.emit(
            run_id,
            "phase.finished",
            "Amended" if amend else "Committed",
            {
                "phase": "commit",
                "amend": amend,
                "branch": branch,
                "commit_sha": sha,
                "message": message,
                **({"version": decision.version} if decision else {}),
                "files": files,
                "diff": diff[:200_000],
            },
        )
        return {
            "branch": branch,
            "commit_sha": sha,
            "changed_files": files,
            # The commit decision is spent: the structured instruction rides
            # on in `commit_decision` (publish reads it), but no routing
            # decision outlives the node that executed it.
            "delegate": None,
            "brief": None,
        }

    async def publish(self, state: RunState) -> RunState:
        provider = self.provider_for(state)
        if not provider.supports_pull_requests or not state.get("repo"):
            return {}
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Publishing branch", {"phase": "publish"})
        # The orchestrator's commit decision owns the merge request's title
        # (the description rides in the body); without one — a legacy
        # checkpoint — the task's first line is the title, as it always was.
        decision = state.get("commit_decision")
        title = (
            decision.mr_title
            if decision
            else state["task"].strip().splitlines()[0][:72] or "OpenFactory change"
        )
        pr = await provider.publish(
            Path(state["workspace"]),
            repo_ref=state.get("repo"),
            title=title,
            body=_pr_body(state),
        )
        if pr is None:
            return {}
        await self.store.update_run(
            run_id,
            pr_url=pr.url,
            pr_number=pr.number,
            pr_state=pr.state,
        )
        await self.emit(
            run_id,
            "phase.finished",
            f"Opened PR #{pr.number}",
            {
                "phase": "publish",
                "pr_url": pr.url,
                "pr_number": pr.number,
                "pr_state": pr.state,
            },
        )
        return {
            "pr_url": pr.url,
            "pr_number": pr.number,
            "pr_state": pr.state,
        }

    async def pr_review(self, state: RunState) -> RunState:
        if not state.get("pr_number"):
            return {}
        if not self.settings.pr_review:
            return {"review_decision": PR_REVIEW_APPROVE}
        run_id = state["run_id"]
        await self.emit(
            run_id, "phase.started", "Waiting for review", {"phase": "pr_review"}
        )
        answer = interrupt(
            {
                "kind": "pr_review",
                "title": f"Review pull request #{state['pr_number']}",
                "question": (
                    f"PR #{state['pr_number']} is ready for review. Approve to merge "
                    "it, or reject to close it."
                ),
                "pr_url": state.get("pr_url"),
                "pr_number": state.get("pr_number"),
                "branch": state.get("branch"),
                "commit_sha": state.get("commit_sha"),
                "summary": state.get("summary"),
                "choices": list(PR_REVIEW_CHOICES),
                "destructive": list(PR_REVIEW_DESTRUCTIVE),
            }
        )
        await self.emit(
            run_id, "phase.finished", "Review received", {"phase": "pr_review"}
        )
        choice, remark = choice_and_remark(answer)
        return {"review_decision": choice, "review_remark": remark}

    async def merge(self, state: RunState) -> RunState:
        number = state.get("pr_number")
        if not number:
            return {}
        provider = self.provider_for(state)
        decision = str(state.get("review_decision") or "")
        if decision not in PR_REVIEW_CHOICES:
            # Only a tampered or outdated run gets here: touch nothing.
            raise RuntimeError(f"{decision!r} is no decision about a pull request")
        # First, so that a refused merge does not lose the remark.
        await self._post_remark(state, provider, number)
        if decision == PR_REVIEW_REJECT:
            return await self._close_pr(state, provider, number)
        return await self._merge_pr(state, provider, number)

    async def _post_remark(self, state: RunState, provider: RepoProvider, number) -> None:
        """The human's remark as a comment: no agent follows that could read it."""
        remark = state.get("review_remark")
        if not remark:
            return
        message, reason = f"Posted your remark on PR #{number}", None
        try:
            await provider.comment_on_pull_request(state.get("repo"), int(number), remark)
        except (GitError, GitHubError) as exc:
            # A missing comment does not hold up the decision.
            message, reason = f"Could not post your remark on PR #{number}", str(exc)
        data = {"stream": "system", "phase": "merge", "remark": remark}
        if reason:
            data["reason"] = reason
        await self.emit(state["run_id"], "log", message, data)

    async def _merge_pr(self, state: RunState, provider: RepoProvider, number) -> RunState:
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", f"Merging PR #{number}", {"phase": "merge"})
        merged_sha = await provider.merge_pull_request(
            state.get("repo"), int(number), title=state["task"].splitlines()[0][:72]
        )
        await self.store.update_run(run_id, pr_state="merged", merged_sha=merged_sha or None)
        await self.emit(
            run_id,
            "phase.finished",
            f"Merged PR #{number}",
            {"phase": "merge", "merged": True, "pr_number": number, "merged_sha": merged_sha},
        )
        return {
            "pr_state": "merged",
            "merged_sha": merged_sha or None,
            "summary": f"Merged PR #{number}: {state.get('summary') or state['task']}",
        }

    async def _close_pr(self, state: RunState, provider: RepoProvider, number) -> RunState:
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", f"Closing PR #{number}", {"phase": "merge"})
        pr = await provider.close_pull_request(state.get("repo"), int(number))
        await self.store.update_run(run_id, pr_state=pr.state or "closed")
        await self.emit(
            run_id,
            "phase.finished",
            f"Rejected PR #{number}",
            {"phase": "merge", "merged": False, "closed": True, "pr_number": number},
        )
        summary = state.get("summary") or "Change implemented"
        return {
            "pr_state": pr.state or "closed",
            "summary": f"{summary} (PR #{number} rejected and closed)",
        }

    async def done(self, state: RunState) -> RunState:
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        try:
            await self.deps.agent.close_run(run_id)
        except Exception:  # noqa: BLE001 - never fail a finished run here
            await self.emit(
                run_id,
                "log",
                "Could not delete run conversations; next start retries",
                {"stream": "system"},
            )
        await self.emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    @staticmethod
    def after_orchestrator(state: RunState) -> str:
        """The hub's exits: ask, either delegate, commit — or the commit the
        graph refused because a conflict is unresolved, or an unusable
        decision, both of which go straight to the human, uncounted."""
        if state.get("question"):
            return "clarify"
        if state.get("conflict_ignored") or state.get("protocol_breach"):
            return "escalation"
        decision = state.get("delegate")
        if decision is None:
            return "implementer"
        if decision.role == AgentRole.TESTER:
            return "tester"
        if decision.role == "commit":
            return "commit"
        return "implementer"

    def _delegate_rounds_exhausted(self, state: RunState) -> bool:
        """One role's delegate rounds passed the bound since the last commit.

        The per-role counters are the relay's own bound: an orchestrator
        that never chooses commit cannot loop the delegates forever. Each
        role gets the full bound's worth of rounds, one that ended with a
        question included — the escalation fires only above it. The counters
        reset the moment the orchestrator chose commit.
        """
        return max(
            state.get("tester_rounds") or 0,
            state.get("implementer_rounds") or 0,
        ) > self.settings.attempts

    def _after_delegate(self, state: RunState) -> str:
        """Both delegates leave their round the same way."""
        if state.get("view_violation"):
            return "escalation"
        # Not the delegate's own question: no account can run its round.
        if state.get("question"):
            return "clarify"
        # The relay's own bound: too many delegate rounds since the last
        # commit parks the run on the human instead of looping forever.
        if self._delegate_rounds_exhausted(state):
            return "escalation"
        # A conflict resolution round continues the rebase — a commit can
        # never bypass an unresolved conflict; the normal flow returns to
        # the orchestrator, carrying the round's report-back. An open question
        # comes first: nothing moves on while a delegate waits for its answer.
        if state.get("open_question"):
            return "orchestrator"
        return "rebase" if state.get("conflict_report") else "orchestrator"

    def after_tester(self, state: RunState) -> str:
        return self._after_delegate(state)

    def after_implementer(self, state: RunState) -> str:
        return self._after_delegate(state)

    @staticmethod
    def after_clarify(state: RunState) -> str:
        """The answer returns to the asking role's own node."""
        return str(state.get("question_agent") or AgentRole.IMPLEMENTER)

    def after_gate(self, state: RunState, next_ok: str) -> str:
        if state.get("checks_unavailable"):
            return "escalation"
        if state.get("check_report"):
            if state.get("gate_rerun") or (state.get("attempts") or 0) >= self.settings.attempts:
                return "escalation"
            # A failed gate loops back to the orchestrator with its report.
            return "orchestrator"
        return next_ok

    def after_checks(self, state: RunState) -> str:
        return self.after_gate(state, "quality")

    def after_quality(self, state: RunState) -> str:
        return self.after_gate(state, "tests")

    def after_tests(self, state: RunState) -> str:
        return self.after_gate(state, "implementation_reviewer")

    def after_implementation_reviewer(self, state: RunState) -> str:
        """The verdict's exits: ask, publish, orchestrator, or escalate."""
        if state.get("question"):
            return "clarify"
        if state.get("protocol_breach"):
            return "escalation"
        if state.get("review_approved"):
            provider = self.provider_for(state)
            if provider.supports_pull_requests and state.get("repo"):
                return "publish"
            return "done"
        if (state.get("attempts") or 0) >= self.settings.attempts:
            return "escalation"
        return "orchestrator"

    @staticmethod
    def after_escalation(state: RunState) -> str:
        """Back to the breaching role, the gates, or the orchestrator; Cancel
        raised in the node."""
        return state.get("escalation_return") or "orchestrator"

    def after_rebase(self, state: RunState) -> str:
        """A stopped rebase goes to the orchestrator; a landed one to checks.

        Every conflict is an automatic attempt: once `attempts` is reached,
        the human decides via `escalation` instead of another delegate round.
        """
        if state.get("conflict_report"):
            if (state.get("attempts") or 0) >= self.settings.attempts:
                return "escalation"
            return "orchestrator"
        return "checks"

    @staticmethod
    def after_pr_review(state: RunState) -> str:
        return "merge" if state.get("pr_number") else "done"


def _add_nodes(graph: StateGraph, nodes: _Nodes) -> None:
    for name, node in (
        ("prepare", nodes.prepare),
        ("orchestrator", nodes.orchestrator),
        ("tester", nodes.write_tests),
        ("clarify", nodes.clarify),
        ("implementer", nodes.implementer),
        ("commit", nodes.commit),
        ("rebase", nodes.rebase),
        ("checks", nodes.checks),
        ("quality", nodes.quality),
        ("tests", nodes.tests),
        ("implementation_reviewer", nodes.implementation_reviewer),
        ("escalation", nodes.escalation),
        ("publish", nodes.publish),
        ("pr_review", nodes.pr_review),
        ("merge", nodes.merge),
        ("done", nodes.done),
    ):
        graph.add_node(name, guarded(nodes.store, name, node))


def _add_relay_edges(graph: StateGraph, nodes: _Nodes) -> None:
    """The hub, its delegates, and the questions, up to the commit."""
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "orchestrator")
    graph.add_conditional_edges(
        "orchestrator",
        nodes.after_orchestrator,
        {
            "clarify": "clarify",
            "tester": "tester",
            "implementer": "implementer",
            "commit": "commit",
            "escalation": "escalation",
        },
    )
    for delegate, route in (
        ("tester", nodes.after_tester),
        ("implementer", nodes.after_implementer),
    ):
        graph.add_conditional_edges(
            delegate,
            route,
            {
                "clarify": "clarify",
                "escalation": "escalation",
                "rebase": "rebase",
                "orchestrator": "orchestrator",
            },
        )
    graph.add_conditional_edges(
        "clarify",
        nodes.after_clarify,
        {
            "orchestrator": "orchestrator",
            "tester": "tester",
            "implementer": "implementer",
            "implementation_reviewer": "implementation_reviewer",
        },
    )
    graph.add_edge("commit", "rebase")


def _add_gate_edges(graph: StateGraph, nodes: _Nodes) -> None:
    """From the rebase through the gates: onwards, back to the hub, or to the human."""
    for gate, route, onwards in (
        ("rebase", nodes.after_rebase, "checks"),
        ("checks", nodes.after_checks, "quality"),
        ("quality", nodes.after_quality, "tests"),
        ("tests", nodes.after_tests, "implementation_reviewer"),
    ):
        graph.add_conditional_edges(
            gate,
            route,
            {"orchestrator": "orchestrator", "escalation": "escalation", onwards: onwards},
        )


def _add_closing_edges(graph: StateGraph, nodes: _Nodes) -> None:
    """The review, the escalation, and publication."""
    graph.add_conditional_edges(
        "implementation_reviewer",
        nodes.after_implementation_reviewer,
        {
            "clarify": "clarify",
            "publish": "publish",
            "done": "done",
            "orchestrator": "orchestrator",
            "escalation": "escalation",
        },
    )
    graph.add_conditional_edges(
        "escalation",
        nodes.after_escalation,
        {
            "orchestrator": "orchestrator",
            "implementation_reviewer": "implementation_reviewer",
            "rebase": "rebase",
        },
    )
    graph.add_edge("publish", "pr_review")
    graph.add_conditional_edges(
        "pr_review", nodes.after_pr_review, {"merge": "merge", "done": "done"}
    )
    graph.add_edge("merge", "done")
    graph.add_edge("done", END)


def build_graph(deps: GraphDeps, checkpointer):
    nodes = _Nodes(deps)
    graph = StateGraph(RunState)
    _add_nodes(graph, nodes)
    _add_relay_edges(graph, nodes)
    _add_gate_edges(graph, nodes)
    _add_closing_edges(graph, nodes)
    return graph.compile(checkpointer=checkpointer)
