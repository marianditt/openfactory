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
sections already say — requirements, design, code, or tests are never
the hub's to invent. A done round carries a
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

The relay is bounded per role: each completed tester / implementer round
increments its role's counter, and passing the same `OPENFACTORY_ATTEMPTS`
bound on either counter — above it, on the call past the bound's worth of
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
`attempts` counter; a `clarify` never counts. Once `attempts` is reached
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
    DelegateResult,
    HumanAnswer,
)
from ..agents.dossier import QUALITY_SECTION, append_outbox_facts
from ..checks import PRECOMMIT, PREPUSH, GateRunner, resolve_checks
from ..config import Settings
from ..connectors.github import issue_number
from ..connectors.repos import RebaseResult, RepoProvider, get_repo_provider
from ..events import EventRecorder
from ..layout import load_layout, parse_layout
from ..models import (
    GATE_CANCEL,
    GATE_CHOICES,
    GATE_CONTINUE,
    GATE_DESTRUCTIVE,
    GATE_RETRY,
    CheckSpec,
    EscalationOrigin,
    InterruptKind,
    InterruptStatus,
    ProtocolBreach,
    ViewViolation,
)
from ..quality import QualityGate, QualityOutcome, get_quality_gate
from ..store import Store
from ..views import (
    inventory,
    inventory_changes,
    role_view,
)
from .state import RunState

# Choices offered by the `pr_review` interrupt. Decisions are deterministic
# actions, so the human answers with one of these exact strings — the cockpit
# renders them as buttons and the respond API refuses anything else. The graph
# compares them by equality; free text is never parsed into an action.
PR_REVIEW_APPROVE = "Approve and merge"
PR_REVIEW_REJECT = "Reject and close"
PR_REVIEW_LEAVE_OPEN = "Leave open"
PR_REVIEW_CHOICES = [PR_REVIEW_APPROVE, PR_REVIEW_REJECT, PR_REVIEW_LEAVE_OPEN]

# Which listed choices perform a destructive action. The cockpit styles
# exactly these as danger buttons — it never guesses from the label text.
PR_REVIEW_DESTRUCTIVE = [PR_REVIEW_REJECT]

_REPORT_IN_EVENT = 2000


class RunCancelled(Exception):
    """Raised on node entry (or at escalation) when the user cancels a run."""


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
    phase: str,
    request: AgentSend,
) -> tuple[AgentResult, str | None]:
    """One decision round, with a single in-session correction on breach.

    The role keeps its own session and its full context, so a malformed
    line can be corrected without losing the round's input or guessing a
    decision from partial wire data. The correction prompt states the
    exact contract violation and the closed set of valid options; if the
    second round still fails the contract, the caller parks the run on
    the human instead of failing it.
    """
    result = await runner.send(request=request, emit=emit_fn)
    if not isinstance(result, AgentDone):
        return result, None
    try:
        validated_decision(result)
        return result, None
    except RuntimeError as exc:
        detail = str(exc)
        await emit_fn(
            "log",
            f"Invalid {AgentRole(phase).label} decision; requesting correction round",
            {"stream": "system", "phase": phase},
        )
        correction = (
            f"{detail}\n\n"
            "Reply with a single valid OPENFACTORY_RESULT line and nothing "
            "else. Choose exactly one of the options in your role contract, "
            "include every required field, close every JSON object, or ask "
            "the human one focused question with a valid question line."
        )
        # The correction rides the next inbox as its own section — never
        # in the human's voice — while a human note riding in the answer
        # (a surgical Continue) stays beside it, never replaced.
        retried = await runner.send(
            request=request.model_copy(update={"correction": correction}), emit=emit_fn
        )
        if not isinstance(retried, AgentDone):
            return retried, None
        try:
            validated_decision(retried)
        except RuntimeError as breach:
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


def _quality_report(workspace: Path, outcome: QualityOutcome) -> str:
    """The quality report, split by the role whose view holds each file.

    The orchestrator briefs one role from one section, so neither a test path
    nor its content reaches the implementer, and no source reaches the tester.
    """
    view = role_view(AgentRole.TESTER, parse_layout(workspace))
    sections = []
    for role, title, owned in (
        (AgentRole.TESTER, "test files", True),
        (AgentRole.IMPLEMENTER, "source files", False),
    ):
        findings = [f for f in outcome.findings if (view.owns(f.file) is not None) is owned]
        if findings:
            sections.append(
                f"### {QUALITY_SECTION} {role} ({title})\n\n{QualityOutcome(findings).report}"
            )
    return "\n\n".join(sections)


def _round_start(state: RunState, workspace: Path) -> dict[str, str]:
    """The workspace before this round, also when a pause interrupted it."""
    blocked = state.get("blocked")
    return (blocked.baseline if blocked else None) or inventory(workspace)


async def wait_until_unblocked(
    store: Store, run_id: str, agent: str, reason: str, blocked: Blocked
) -> RunState:
    """Park the run until the user continues it; the round then repeats."""
    decision = interrupt(
        {
            "kind": "blocked",
            "title": "Waiting for an AI account",
            "question": reason,
            "agent": agent,
            "retry_at": blocked.retry_at.isoformat() if blocked.retry_at else None,
            "choices": [GATE_CONTINUE, GATE_CANCEL],
            "destructive": [GATE_CANCEL],
        }
    )
    if decision == GATE_CANCEL:
        await store.request_cancel(run_id)
        raise RunCancelled("cancelled by user while waiting for an AI account")
    return {"question": None}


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


def _escalation_answer(answer: object) -> tuple[str, str | None]:
    """The escalation's answer: its choice, and the optional note beside it.

    The runner resumes with the bare choice string, or — when the human
    attached a note for the orchestrator — a small dict carrying both.
    Anything unrecognized keeps the non-destructive branch, exactly as
    prose at the decision always has: free text is never parsed into a
    cancel.
    """
    if isinstance(answer, dict):
        choice = str(answer.get("choice") or "")
        prompt = answer.get("prompt")
        note = str(prompt).strip() if prompt is not None else ""
        return choice, (note or None)
    return str(answer), None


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

    That is every answered clarification and every note beside an escalation
    decision: both can decide what the change has to do.
    """
    answers = []
    for item in reversed(await store.list_interrupts(run_id, InterruptStatus.ANSWERED)):
        if item.kind is InterruptKind.CLARIFY:
            asker, answer = AgentRole(item.payload["agent"]).label, item.response
        elif item.kind is InterruptKind.ESCALATION:
            asker, answer = "factory", item.prompt
        else:
            continue
        if answer:
            answers.append(
                HumanAnswer(asker=asker, question=item.body or item.title, answer=answer)
            )
    return answers


async def _load_repo_checks(
    store: Store, repo_ref: str | None
) -> tuple[list[CheckSpec] | None, str]:
    """Load a repo's saved checks and its optional gate setup command.

    `None` checks means there is no saved config, so the settings fallback
    applies. An explicit (possibly empty) saved config wins. Setup is
    shared by both gate stages and by the rebase that precedes them.
    """
    if not repo_ref:
        return None, ""
    stored = await store.list_repo_checks(repo_ref)
    configured = await store.get_factory_setting(f"repo_checks_configured:{repo_ref}")
    if not (stored or configured == "1"):
        return None, ""
    checks = [
        CheckSpec(**{k: v for k, v in item.items() if k in ("name", "command", "stage")})
        for item in stored
    ]
    return checks, await store.get_repo_checks_setup(repo_ref)


def build_graph(deps: GraphDeps, checkpointer):
    settings = deps.settings
    store = deps.store
    recorder = deps.recorder
    quality_gate = deps.quality_gate or get_quality_gate(settings)

    async def emit(run_id: str, type: str, message: str | None = None, data: dict | None = None):
        return await recorder.emit(run_id, type, message=message, data=data or {})

    def provider_for(state: RunState) -> RepoProvider:
        return get_repo_provider(settings, state.get("repo"))

    async def every_check(state: RunState) -> list[CheckSpec]:
        """The commands of both gate stages, setup first, in running order."""
        repo_checks, setup_command = await _load_repo_checks(store, state.get("repo"))
        setup = [CheckSpec(name="setup", command=setup_command)] if setup_command else []
        return setup + [
            spec
            for stage in (PRECOMMIT, PREPUSH)
            for spec in resolve_checks(settings, stage, repo_checks)
        ]

    def agent_round(fn):
        """A round that ends without pausing leaves no pause behind."""

        @functools.wraps(fn)
        async def node(state: RunState) -> RunState:
            return {"blocked": None, **await fn(state)}

        return node

    def guarded(name: str, fn):
        """Check cancellation on entry to every node, without a guard phase."""
        async def node(state: RunState) -> RunState:
            if await store.is_cancel_requested(state["run_id"]):
                raise RunCancelled(f"cancelled by user before {name}")
            return await fn(state)

        node.__name__ = name
        return node

    async def prepare(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Preparing workspace", {"phase": "prepare"})
        workspace = (settings.workspaces_dir / run_id).resolve()
        provider = provider_for(state)
        base_sha = await provider.prepare(workspace, state.get("repo"))
        # The layout contract: the root `apps:` registry of the workspace's
        # openfactory.yaml is the one place that decides which paths are
        # source and which are test. It is loaded and validated here —
        # before any agent sees the workspace — so a missing app or an
        # unmapped path fails the run with the app path and the offending
        # glob, never as a surprise mid-run. The plan workflow skips this
        # gate: it files issues, it never judges the tree.
        layout = load_layout(workspace)
        if layout.apps:
            await emit(
                run_id,
                "log",
                "Resolved workspace layout: "
                + ", ".join(f"{app.name} at {app.path}" for app in layout.apps),
                {
                    "stream": "system",
                    "phase": "prepare",
                    "apps": [
                        {
                            "name": app.name,
                            "path": app.path,
                            "tests": list(app.tests),
                        }
                        for app in layout.apps
                    ],
                },
            )
        # The issue entry point: the workflow — never the agent — pulls the
        # selected issue with the backend-owned token, and the content becomes
        # the agent prompt. Only text crosses toward the session, and a
        # provider that cannot resolve the reference fails the run here
        # instead of silently downgrading it to the short task label.
        issue_text = None
        if state.get("issue"):
            issue_text = await provider.issue_content(state.get("repo"), state.get("issue"))
            await emit(
                run_id,
                "log",
                "Loaded selected issue as prompt",
                {"stream": "system", "phase": "prepare", "issue": state.get("issue")},
            )
        await store.update_run(run_id, base_sha=base_sha)
        await emit(
            run_id,
            "phase.finished",
            "Workspace ready",
            {"phase": "prepare", "base_sha": base_sha, "provider": provider.name},
        )
        return {
            "workspace": str(workspace),
            "base_sha": base_sha,
            "issue_text": issue_text,
        }

    @agent_round
    async def orchestrator(state: RunState) -> RunState:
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
        await emit(run_id, "phase.started", "Routing round", {"phase": "orchestrator"})

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        feedback = state.get("review_feedback")
        workspace = Path(state["workspace"])
        result, breach = await send_validated_round(
            deps.orchestrator,
            agent_emit,
            phase="orchestrator",
            request=AgentSend(
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                check_report=state.get("check_report"),
                check_stage=state.get("check_stage"),
                conflict_report=state.get("conflict_report"),
                delegate_result=state.get("delegate_result"),
                review_feedback=feedback.render() if feedback else None,
                workspace=workspace,
                run_id=run_id,
                checks=await every_check(state),
            ),
        )
        if breach is not None:
            # Neither round produced a decision from the closed set. No
            # delegate is selected and no decision is guessed: the human
            # gets the contract violation and decides whether to continue
            # with the orchestrator or cancel. Nothing is counted.
            return {
                "answer": None,
                "question": None,
                "question_agent": None,
                "delegate": None,
                "brief": None,
                "protocol_breach": ProtocolBreach(role="orchestrator", detail=breach),
            }
        if isinstance(result, AgentFailure):
            return failed_round(result)
        if isinstance(result, AgentQuestion):
            await emit(
                run_id,
                "phase.finished",
                "Waiting for clarification",
                {"phase": "orchestrator", "status": "question"},
            )
            return {
                "answer": None,
                "question": result.question,
                "question_agent": str(AgentRole.ORCHESTRATOR),
                "delegate": None,
                "brief": None,
            }

        assert isinstance(result, AgentDone)
        decision = validated_decision(result).delegate
        assert decision is not None
        updates: RunState = {
            "answer": None,
            "question": None,
            "question_agent": None,
            "delegate": decision,
            "brief": decision.brief,
            # The raw reports and the previous delegate's result were
            # consumed by this round; the session keeps the conversation,
            # and only the brief rides into the next delegate.
            "check_report": None,
            "check_stage": None,
            "review_feedback": None,
            "delegate_result": None,
            "view_violation": None,
            # `conflict_report` stays in state through the delegate's
            # resolution round: `after_implementer` / `after_tester` use it to
            # route back to `rebase`, which continues the stopped rebase and
            # clears it. Delegates never receive the report — only the brief.
            "summary": result.payload.summary or state.get("summary") or state["task"],
        }
        if decision.role == "commit":
            assert decision.commit is not None
            if state.get("conflict_report"):
                # Committing past an unresolved conflict is never executed:
                # the edge is unavailable while the rebase is stopped — the
                # skill and the conflict round's prompt both say so. A
                # decision that ignores that is not a run failure and never
                # a commit: the round is uncounted and the first violation
                # is the human's to judge, with the conflict still in
                # place for the orchestrator to delegate properly.
                updates["delegate"] = None
                updates["brief"] = None
                updates["conflict_ignored"] = True
                await emit(
                    run_id,
                    "phase.finished",
                    "Commit refused: unresolved rebase conflict",
                    {
                        "phase": "orchestrator",
                        "status": "conflict_ignored",
                        "delegate": "commit",
                    },
                )
                return updates
            # The relay's completion signal: the per-role delegate counters
            # measured rounds since the last commit, so they reset here —
            # the next cycle starts its own count.
            updates["commit_decision"] = decision.commit
            updates["tester_rounds"] = 0
            updates["implementer_rounds"] = 0
        await emit(
            run_id,
            "phase.finished",
            "Routed to " + decision.role,
            {
                "phase": "orchestrator",
                "status": "done",
                "delegate": decision.role,
                **({"brief": decision.brief} if decision.brief else {}),
                **(
                    {"commit": decision.commit.model_dump(mode="json")}
                    if decision.commit
                    else {}
                ),
            },
        )
        return updates

    @agent_round
    async def write_tests(state: RunState) -> RunState:
        """One testing round: a question, or the falsifying tests.

        The tester writes the tests that would falsify a buggy implementation
        of the orchestrator's brief — before any implementation exists, from
        that brief alone, at the paths the layout manifest declares as tests.
        Its context is frozen at `prepare` and carries only those paths.
        A question pauses through `clarify` and the human's answer returns to
        this same session. The round's changed files are never the agent's
        to report: the node diffs the workspace before and after the round,
        validates every derived change against the declared test globs — a
        path outside them is never accepted and escalates to the human at
        once, with nothing counted, naming it — and a round that only asks
        is guarded the same way, so a rogue write before the question cannot
        slip through unattributed. Every done round reports
        back to the orchestrator: its summary — the context the hub and any
        follow-up round need — beside the derived changed paths.
        """
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Writing tests", {"phase": "tester"})
        workspace = Path(state["workspace"])

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        before = _round_start(state, workspace)
        result = await deps.tester.send(
            request=AgentSend(
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                brief=state.get("brief"),
                workspace=workspace,
                run_id=run_id,
                checks=await every_check(state),
                unfinished=inventory_changes(before, inventory(workspace)),
            ),
            emit=agent_emit,
        )
        if isinstance(result, AgentFailure):
            return failed_round(result, before)
        changed = inventory_changes(before, inventory(workspace))
        # The round's outbox archive gains the paths the factory derived —
        # the agent never reports changed files itself (ADR 0033).
        append_outbox_facts(
            workspace,
            str(AgentRole.TESTER),
            "Changed files (derived by the factory)",
            changed,
        )
        # Parse-only, never the full validation: `prepare` already judged
        # the tree, and this re-read happens mid-run, while the run
        # itself is changing the tree. The declared test globs decide what
        # the tester may change — anything else, derived from the
        # workspace rather than reported, is never accepted: the round is
        # uncounted and escalates to the human at once.
        offenders, bounds = _view_offenders(workspace, AgentRole.TESTER, changed)
        if offenders:
            await emit(
                run_id,
                "phase.finished",
                "Changes refused: outside tester view",
                {"phase": "tester", "status": "view_violation", "offenders": offenders},
            )
            return {
                "answer": None,
                "question": None,
                "question_agent": None,
                "brief": None,
                "delegate": None,
                "view_violation": ViewViolation(
                    role=str(AgentRole.TESTER),
                    offenders=offenders,
                    bounds=list(bounds),
                ),
            }
        if isinstance(result, AgentQuestion):
            await emit(
                run_id,
                "phase.finished",
                "Waiting for clarification",
                {"phase": "tester", "status": "question"},
            )
            return {
                "answer": None,
                "question": result.question,
                "question_agent": str(AgentRole.TESTER),
            }

        done = _validate_done(result)
        await emit(
            run_id,
            "phase.finished",
            "Tests ready",
            {
                "phase": "tester",
                "status": "done",
                "tests": changed,
                **({"summary": done.summary} if done.summary else {}),
            },
        )
        return {
            "answer": None,
            "question": None,
            "question_agent": None,
            "brief": None,
            "delegate": None,
            # The round's report-back to the orchestrator: the role, the
            # summary the agent authored, and the paths the factory derived
            # from the workspace. This is all the orchestrator sees of the
            # round — the session's conversation never crosses roles.
            "delegate_result": DelegateResult(
                role=AgentRole.TESTER,
                summary=done.summary or "the tests are ready",
                changed_files=changed,
            ),
            # One completed tester round on the per-role counter; the
            # orchestrator's commit decision (or a human Continue) resets it.
            "tester_rounds": (state.get("tester_rounds") or 0) + 1,
        }

    async def clarify(state: RunState) -> RunState:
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
            return await wait_until_unblocked(store, run_id, asker, question, blocked)
        await emit(run_id, "phase.started", "Clarification needed", {"phase": "clarify"})
        answer = interrupt(
            {
                "kind": "clarify",
                "title": f"The {AgentRole(asker).label} needs a clarification",
                "question": question,
                "agent": asker,
                "return_to": asker,
            }
        )
        await emit(run_id, "phase.finished", "Clarified", {"phase": "clarify"})
        return {"answer": str(answer)}

    @agent_round
    async def implementer(state: RunState) -> RunState:
        """One implementing round: a question, or the code change.

        The implementer codes from the orchestrator's relayed brief alone,
        behind the information barrier: every declared test path is outside
        its view. Like the tester, the round's changed files are never the
        agent's to report — the node diffs the workspace before and after
        the round, and a derived change at a declared test path (or any
        path outside the implementer's view) is never accepted and
        escalates to the human at once, with nothing counted; a round
        that only asks is guarded the same way. Every done round reports
        back to the orchestrator — its summary, the context the hub and
        any follow-up round need, beside the derived changed paths — and
        the round always returns there so the orchestrator can decide what
        happens next.
        """
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Implementing", {"phase": "implementer"})
        workspace = Path(state["workspace"])

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        before = _round_start(state, workspace)
        result = await deps.agent.send(
            request=AgentSend(
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                brief=state.get("brief"),
                workspace=workspace,
                run_id=run_id,
                unfinished=inventory_changes(before, inventory(workspace)),
            ),
            emit=agent_emit,
        )
        if isinstance(result, AgentFailure):
            return failed_round(result, before)
        question = (
            result.question
            if isinstance(result, AgentQuestion)
            else None
        )
        changed = inventory_changes(before, inventory(workspace))
        # The round's outbox archive gains the paths the factory derived —
        # the agent never reports changed files itself (ADR 0033).
        append_outbox_facts(
            workspace,
            str(AgentRole.IMPLEMENTER),
            "Changed files (derived by the factory)",
            changed,
        )
        # The barrier's backstop on real file changes: no derived change
        # may sit at a declared test path — the tests are the tester's,
        # and the implementer's view denies every one of them. Such a
        # change is never accepted: the round is uncounted and escalates
        # to the human at once.
        offenders, bounds = _view_offenders(
            workspace, AgentRole.IMPLEMENTER, changed
        )
        if offenders:
            await emit(
                run_id,
                "phase.finished",
                "Changes refused: outside implementer view",
                {"phase": "implementer", "status": "view_violation", "offenders": offenders},
            )
            return {
                "answer": None,
                "question": None,
                "question_agent": None,
                "brief": None,
                "delegate": None,
                "view_violation": ViewViolation(
                    role=str(AgentRole.IMPLEMENTER),
                    offenders=offenders,
                    bounds=list(bounds),
                ),
            }
        await emit(
            run_id,
            "phase.finished",
            "Implementation ready" if question is None else "Waiting for clarification",
            {
                "phase": "implementer",
                "status": "question" if question else "done",
                **(
                    {"summary": result.payload.summary}
                    if isinstance(result, AgentDone) and result.payload.summary
                    else {}
                ),
            },
        )
        updates: RunState = {
            "question": question,
            "question_agent": str(AgentRole.IMPLEMENTER) if question else None,
            "brief": None,
            "delegate": None,
        }
        if question is None:
            done = _validate_done(result)
            # The round's report-back to the orchestrator: the role, the
            # summary the agent authored, and the paths the factory derived
            # from the workspace. This is all the orchestrator sees of the
            # round — the session's conversation never crosses roles.
            updates["delegate_result"] = DelegateResult(
                role=AgentRole.IMPLEMENTER,
                summary=done.summary or "the change is implemented",
                changed_files=changed,
            )
            # One completed implementer round on the per-role counter; the
            # orchestrator's commit decision (or a human Continue) resets it.
            updates["implementer_rounds"] = (state.get("implementer_rounds") or 0) + 1
            updates["summary"] = done.summary or state.get("summary") or "Change implemented"
        return updates

    def _conflict_report_of(result: RebaseResult) -> ConflictReport:
        return ConflictReport(
            base_branch=result.base_branch,
            base_sha=result.base_sha,
            head_sha=result.head_sha,
            conflicts=list(result.conflicts),
            output=result.output,
        )

    async def rebase(state: RunState) -> RunState:
        """Move the one run commit onto the latest base before the gates.

        Runs immediately after `commit`, always: the quality gate judges every
        project, with or without configured checks. A stopped rebase hands
        its typed conflict report to `orchestrator`, which delegates resolution to the tester, the implementer, or both;
        each resolution round returns here to continue the rebase. A conflict
        is one automatic attempt on the shared `attempts` counter.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        phase = "rebase"
        provider = provider_for(state)
        pending = state.get("conflict_report")
        report = (
            await provider.continue_rebase(workspace, state.get("repo"))
            if pending
            else await provider.rebase(workspace, state.get("repo"))
        )
        if report.status == "conflict":
            attempts = (state.get("attempts") or 0) + 1
            await emit(
                run_id,
                "log",
                f"Rebase onto {report.base_branch or 'latest base'} stopped with "
                f"{len(report.conflicts)} conflict(s); delegating resolution "
                f"(attempt {attempts} of {settings.attempts})",
                {
                    "stream": "system",
                    "phase": phase,
                    "conflicts": list(report.conflicts),
                    "attempt": attempts,
                },
            )
            return {
                "conflict_report": _conflict_report_of(report),
                "attempts": attempts,
            }

        updates = await _persist_move(state, provider, report)
        updates["conflict_report"] = None
        if not pending:
            await emit(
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
        await emit(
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
        state: RunState, provider: RepoProvider, result: RebaseResult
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
        await store.update_run(run_id, **store_fields)
        # No log line here: the phase's finish reports the move with its SHAs.
        return updates

    async def _repo_touched(state: RunState, provider: RepoProvider) -> bool:
        """Whether the run changed the repository, committed or not.

        Determined statically (no agent), against the recorded base.
        """
        workspace = Path(state["workspace"])
        _, committed = await provider.diff(workspace, state.get("base_sha"))
        has_uncommitted = getattr(provider, "has_uncommitted_changes", None)
        dirty = True if has_uncommitted is None else await has_uncommitted(workspace)
        return bool(committed or dirty)

    async def quality(state: RunState) -> RunState:
        """The factory's gate: complexity and duplication, on every project.

        A failure counts as one attempt and loops back like the other gates.
        Analyzers that cannot answer go to the human, uncounted.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        passed: RunState = {"check_report": None, "check_stage": None, "checks_unavailable": False}

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        if not await _repo_touched(state, provider_for(state)):
            await emit(
                run_id,
                "phase.finished",
                "Quality skipped: no repository changes",
                {"phase": "quality", "skipped": True, "reason": "repo_not_touched"},
            )
            return passed

        await emit(run_id, "phase.started", "Checking code quality", {"phase": "quality"})
        outcome = await quality_gate.run(workspace, run_id=run_id, emit=agent_emit)
        if outcome.passed:
            await emit(
                run_id,
                "phase.finished",
                "Quality passed",
                {"phase": "quality", "passed": True, "failed": []},
            )
            return passed

        attempts = state.get("attempts") or 0
        if outcome.unavailable:
            report = outcome.report
        else:
            attempts += 1
            report = _quality_report(workspace, outcome)
            await store.save_quality_report(run_id, outcome.full_report)
        await emit(
            run_id,
            "phase.finished",
            "Quality gate could not run" if outcome.unavailable else "Quality failed",
            {
                "phase": "quality",
                "passed": False,
                "failed": ["quality"],
                "attempts": attempts,
                "report": report[:_REPORT_IN_EVENT],
                "findings": len(outcome.findings),
                "unavailable": outcome.unavailable,
            },
        )
        return {
            "check_report": report,
            "check_stage": "quality",
            "checks_unavailable": outcome.unavailable,
            "attempts": attempts,
        }

    async def _gate(state: RunState, phase: str, stage: str) -> RunState:
        """Run one QA gate; on failure count it and loop back to orchestrator.

        Both gates run after the single post-commit rebase, so the work has
        already moved onto the latest base before any check executes. Stages
        with no checks stay skipped. A failed round increments the count; only
        the human's Continue resets it. Checks that Docker cannot run are not
        the agents' failure: they go to the human, uncounted.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        repo_checks, setup_command = await _load_repo_checks(store, state.get("repo"))
        specs = resolve_checks(settings, stage, repo_checks)
        if not specs:
            await emit(
                run_id, "phase.started", "Checks skipped", {"phase": phase, "skipped": True}
            )
            await emit(
                run_id,
                "phase.finished",
                "No checks configured",
                {"phase": phase, "skipped": True},
            )
            return {"check_report": None, "check_stage": None, "checks_unavailable": False}

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        provider = provider_for(state)

        if not await _repo_touched(state, provider):
            await emit(
                run_id,
                "phase.finished",
                "Checks skipped: no repository changes",
                {"phase": phase, "skipped": True, "reason": "repo_not_touched"},
            )
            return {"check_report": None, "check_stage": None, "checks_unavailable": False}

        label = "checks" if stage == PRECOMMIT else "tests"
        await emit(
            run_id,
            "phase.started",
            f"Running {label} ({len(specs)})",
            {"phase": phase, "checks": [spec.name for spec in specs], "stage": stage},
        )

        outcome = await deps.gate.run(
            workspace,
            specs,
            run_id=run_id,
            emit=agent_emit,
            setup_command=setup_command,
        )
        if outcome.passed:
            await emit(
                run_id,
                "phase.finished",
                "Checks passed",
                {"phase": phase, "passed": True, "failed": []},
            )
            return {"check_report": None, "check_stage": None, "checks_unavailable": False}

        report = outcome.report
        failed = [result.name for result in outcome.failures]
        attempts = state.get("attempts") or 0
        if not outcome.unavailable:
            attempts += 1
        await emit(
            run_id,
            "phase.finished",
            "Checks could not start" if outcome.unavailable else "Checks failed",
            {
                "phase": phase,
                "passed": False,
                "failed": failed,
                "attempts": attempts,
                "report": report[:_REPORT_IN_EVENT],
            },
        )
        # A failing gate loops back to the orchestrator with its raw report;
        # only the orchestrator, the human's escalation decision, and the
        # event stream see it. No synthesized feedback or static relay.
        return {
            "check_report": report,
            # The stage, not the phase name: escalation uses it to name the
            # failing gate in its origin.
            "check_stage": stage,
            "checks_unavailable": outcome.unavailable,
            "attempts": attempts,
        }

    async def checks(state: RunState) -> RunState:
        return await _gate(state, "checks", PRECOMMIT)

    async def tests(state: RunState) -> RunState:
        return await _gate(state, "tests", PREPUSH)

    @agent_round
    async def implementation_reviewer(state: RunState) -> RunState:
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
        await emit(run_id, "phase.started", "Agent review", {"phase": "implementation_reviewer"})

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        diff, _files = await provider_for(state).diff(
            Path(state["workspace"]), state.get("base_sha")
        )
        result, breach = await send_validated_round(
            deps.implementation_reviewer,
            agent_emit,
            phase="implementation_reviewer",
            request=AgentSend(
                task=state.get("issue_text") or state["task"],
                answer=state.get("answer"),
                diff=diff,
                human_answers=await _human_answers(store, run_id),
                workspace=Path(state["workspace"]),
                run_id=run_id,
                checks=await every_check(state),
            ),
        )
        if isinstance(result, AgentFailure):
            return failed_round(result)
        if breach is not None:
            return {
                "answer": None,
                "question": None,
                "question_agent": None,
                "protocol_breach": ProtocolBreach(role="implementation_reviewer", detail=breach),
            }
        if isinstance(result, AgentQuestion):
            await emit(
                run_id,
                "phase.finished",
                "Waiting for clarification",
                {"phase": "implementation_reviewer", "status": "question"},
            )
            return {
                "answer": None,
                "question": result.question,
                "question_agent": str(AgentRole.IMPLEMENTATION_REVIEWER),
            }

        assert isinstance(result, AgentDone)
        done = validated_decision(result)
        if done.approved:
            await emit(
                run_id,
                "phase.finished",
                "Approved",
                {"phase": "implementation_reviewer", "approved": True},
            )
            return {
                "answer": None,
                "question": None,
                "question_agent": None,
                "review_approved": True,
                "review_feedback": None,
            }

        feedback = done.feedback
        assert feedback is not None
        attempts = (state.get("attempts") or 0) + 1
        await emit(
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
            "answer": None,
            "question": None,
            "question_agent": None,
            "review_approved": False,
            "review_feedback": feedback,
            # A rejection is one automatic attempt on the same counter as
            # the gates and rebase conflicts; the escalation bound covers all.
            "attempts": attempts,
        }

    async def escalation(state: RunState) -> RunState:
        """A failure loop reached its bound, or a role broke a rule: the
        human decides.

        The node is a real phase with its own events, and its interrupt
        names its `origin` — the failing gate's stage label, the implementation reviewer,
        the rebase conflicts, the relay that kept delegating without
        committing, the orchestrator that tried to commit past an
        unresolved conflict, a delegate whose real file changes crossed
        its role view, or a role whose decision could not satisfy its
        closed result protocol — carrying that loop's failure feedback.
        That is deliberately nothing like a clarify's routing: an
        escalation parks the whole run on one decision, never one role's
        session. The answer is one of the listed choices (buttons in the
        cockpit; the respond API refuses anything else), optionally beside
        a free-text note — the human's guidance, delivered to the next
        round when the choice is Continue.

        Continue behaves as if the human were not in the loop: every
        counter — the shared attempts and the per-role delegate rounds —
        resets and `orchestrator` re-runs with the same failure context,
        just as a below-bound loop would, then the amended commit moves
        through rebase → checks → tests → implementation_reviewer again. No feedback is
        synthesized and no relay is statically selected: the orchestrator
        decides. The surgical exception is a violation Continue
        (`conflict_ignored`, `view_violation`, or `protocol_breach`): the
        decision was about the violation, not about buying another batch
        of attempts, so only the violation flag clears and the counters
        keep their counts. Checks that Docker cannot run (`unavailable`)
        are simply tried again, back through the rebase.
        Cancel ends the run as cancelled
        at escalation, which keeps it eligible to resume later for
        verification only.
        """
        run_id = state["run_id"]
        report = state.get("check_report") or ""
        stage_of_failure = state.get("check_stage")
        feedback = state.get("review_feedback")
        attempts = state.get("attempts") or 0
        tester_rounds = state.get("tester_rounds") or 0
        implementer_rounds = state.get("implementer_rounds") or 0
        payload: dict = {
            "kind": "escalation",
            "choices": list(GATE_CHOICES),
            "destructive": list(GATE_DESTRUCTIVE),
            # The escalation alone may carry the human's optional note.
            "prompt": True,
        }
        conflict = state.get("conflict_report")
        violation = state.get("view_violation")
        breach = state.get("protocol_breach")
        if breach is not None:
            # The role could not produce a decision from its closed option
            # set even after one correction in its own session. No decision
            # is guessed and the run never fails: the human gets the exact
            # contract violation and decides whether to continue with that
            # role or cancel, with nothing counted.
            origin = EscalationOrigin.PROTOCOL_BREACH
            role = AgentRole(breach.role).label
            payload["title"] = f"The {role} could not make a valid decision"
            payload["question"] = (
                f"The {role} returned an unusable result even after one "
                "correction round. No decision was guessed and no round was "
                f"counted. Continue with the {role}, or cancel the run?\n\n"
                f"{breach.detail[:_REPORT_IN_EVENT]}"
            )
            cancel_detail = (
                f"the {role} could not satisfy the result protocol:\n"
                f"{breach.detail[:_REPORT_IN_EVENT]}"
            )
        elif violation is not None:
            # A delegate's derived changes crossed its role view: source
            # content from the tester, test content from the implementer.
            # First violation, nothing counted: the offending files are
            # still in the workspace, and the human decides whether the
            # orchestrator gets another round to direct their removal.
            origin = EscalationOrigin.VIEW_VIOLATION
            paths = ", ".join(violation.offenders) or "(none reported)"
            bounds = ", ".join(violation.bounds) or "none declared"
            payload["title"] = f"The {violation.role} crossed its role view"
            payload["question"] = (
                f"The {violation.role} changed files outside its view — "
                "test content and source content must not cross roles. "
                "Nothing was committed and no round was counted. Continue "
                "with the orchestrator (it should direct the offending "
                "changes away), or cancel the run?\n\n"
                f"Offending paths: {paths}\n\n"
                f"Role bounds ({violation.role}): {bounds}"
            )
            cancel_detail = (
                f"the {violation.role} changed files outside its view "
                f"({paths})"
            )
        elif state.get("conflict_ignored"):
            # The orchestrator tried to commit past an unresolved conflict.
            # First violation, nothing counted: the conflict is still in
            # place, and the human decides whether the orchestrator gets
            # another round at delegating its resolution.
            origin = EscalationOrigin.CONFLICT_IGNORED
            assert conflict is not None
            paths = ", ".join(conflict.conflicts) or "(none reported)"
            payload["title"] = "The orchestrator ignored the conflict"
            payload["question"] = (
                "The orchestrator chose to commit while the rebase still has "
                "unresolved conflicts — committing is not available until "
                "they are resolved and the rebase has continued. Continue "
                "with the orchestrator (it should delegate the resolution), "
                "or cancel the run?\n\n"
                f"Conflicted paths: {paths}\n\n"
                f"{conflict.output.strip()[:_REPORT_IN_EVENT]}"
            )
            cancel_detail = (
                "the orchestrator tried to commit past unresolved rebase "
                f"conflicts ({paths}):\n"
                f"{conflict.output.strip()[:_REPORT_IN_EVENT]}"
            )
        elif conflict is not None and not stage_of_failure and not report and feedback is None:
            origin = EscalationOrigin.CONFLICTS
            paths = ", ".join(conflict.conflicts) or "(none reported)"
            payload["title"] = "Rebase conflicts keep recurring"
            payload["question"] = (
                f"The rebase stopped with conflicts {attempts} attempt(s). "
                "Continue with the orchestrator, or cancel the run?\n\n"
                f"Conflicted paths: {paths}\n\n"
                f"{conflict.output.strip()[:_REPORT_IN_EVENT]}"
            )
            cancel_detail = (
                f"the rebase conflicted {attempts} time(s):\n"
                f"{conflict.output.strip()[:_REPORT_IN_EVENT]}"
            )
        elif (
            not stage_of_failure
            and not report
            and feedback is None
            and max(tester_rounds, implementer_rounds) > settings.attempts
        ):
            origin = EscalationOrigin.DELEGATES
            payload["title"] = "The relay never commits"
            payload["question"] = (
                "The orchestrator has called the tester "
                f"{tester_rounds} time(s) and the implementer "
                f"{implementer_rounds} time(s) since the last commit — past "
                f"the {settings.attempts}-round bound. Continue with "
                "the orchestrator, or cancel the run?"
            )
            cancel_detail = (
                f"the orchestrator delegated {tester_rounds} tester "
                f"round(s) and {implementer_rounds} implementer round(s) "
                "without committing"
            )
        elif state.get("checks_unavailable"):
            origin = EscalationOrigin.UNAVAILABLE
            subject = "quality gate" if stage_of_failure == "quality" else "checks"
            payload["title"] = (
                "The quality gate can't run"
                if stage_of_failure == "quality"
                else "The checks can't start"
            )
            payload["question"] = (
                f"Docker could not run the {subject}. The change is safe, and no "
                "attempt was counted. Solve the problem below on the machine "
                "that runs OpenFactory, then try again.\n\n"
                f"{report.strip()[:_REPORT_IN_EVENT]}"
            )
            payload["choices"] = [GATE_RETRY, GATE_CANCEL]
            # Only agents could read a note, and trying again asks none.
            payload["prompt"] = False
            cancel_detail = (
                f"the checks could not start:\n{report.strip()[:_REPORT_IN_EVENT]}"
            )
        elif stage_of_failure or report or feedback is None:
            stage = stage_of_failure or PRECOMMIT
            origin = {
                PREPUSH: EscalationOrigin.TESTS,
                "quality": EscalationOrigin.QUALITY,
            }.get(stage, EscalationOrigin.CHECKS)
            payload["title"] = "QA gate keeps failing"
            payload["question"] = (
                f"The agent did not make the {origin} gate pass "
                f"{attempts} attempt(s). Continue with the "
                "orchestrator, or cancel the run?\n\n"
                f"{report.strip()[:_REPORT_IN_EVENT]}"
            )
            cancel_detail = (
                f"the gate failed {attempts} time(s):\n"
                f"{report.strip()[:_REPORT_IN_EVENT]}"
            )
        else:
            origin = EscalationOrigin.IMPLEMENTATION_REVIEWER
            sections = feedback.render()
            payload["title"] = "The implementation reviewer keeps rejecting"
            payload["question"] = (
                f"The implementation reviewer rejected the change {attempts} time(s). "
                "Continue with the orchestrator, or cancel the run?\n\n"
                f"{sections[:_REPORT_IN_EVENT]}"
            )
            cancel_detail = (
                f"the implementation reviewer rejected the change {attempts} time(s):\n"
                f"{sections[:_REPORT_IN_EVENT]}"
            )
        payload["origin"] = str(origin)
        await emit(
            run_id,
            "phase.started",
            "Waiting for a decision",
            {"phase": "escalation", "origin": str(origin)},
        )
        answer = interrupt(payload)
        choice, human_prompt = _escalation_answer(answer)
        if choice == GATE_CANCEL:
            raise RunCancelled(
                f"cancelled by user at the {origin} escalation: {cancel_detail}"
            )
        await emit(
            run_id,
            "phase.finished",
            "Continuing",
            {
                "phase": "escalation",
                "decision": choice,
                "origin": str(origin),
                **({"prompt": True} if human_prompt else {}),
            },
        )
        if origin is EscalationOrigin.PROTOCOL_BREACH:
            # Surgical: return to the role whose decision breached the
            # contract, with the human's optional note in `<latest_answer>`.
            # Nothing is counted and no decision is synthesized.
            assert breach is not None
            return {
                "protocol_breach": None,
                "escalation_return": breach.role,
                "answer": human_prompt,
            }
        if origin is EscalationOrigin.CONFLICT_IGNORED:
            # Surgical: the decision was about the conflict, not about
            # buying another batch of attempts — only the violation flag
            # clears (the conflict stays for the orchestrator to delegate),
            # and the human's optional note reaches the next round.
            return {
                "conflict_ignored": False,
                "escalation_return": None,
                "answer": human_prompt,
            }
        if origin is EscalationOrigin.VIEW_VIOLATION:
            # Surgical, like the conflict violation: the offending files
            # stay in the workspace for the orchestrator to direct away,
            # nothing is counted, and the human's optional note reaches
            # the next round.
            return {
                "view_violation": None,
                "escalation_return": None,
                "answer": human_prompt,
            }
        if origin is EscalationOrigin.UNAVAILABLE:
            return {
                "check_report": None,
                "check_stage": None,
                "checks_unavailable": False,
                "escalation_return": "rebase",
            }
        # The orchestrator re-delegates from its own session's context; the
        # failure feedback stays in state for this one Continue and is spent
        # when `orchestrator` consumes it. Every counter resets — the shared
        # attempts and the per-role delegate rounds — so Continue buys a full
        # cycle, whatever loop reached the bound. The human's optional note
        # rides the answer channel into the orchestrator's next round.
        return {
            "attempts": 0,
            "tester_rounds": 0,
            "implementer_rounds": 0,
            "escalation_return": None,
            "answer": human_prompt,
        }

    async def commit(state: RunState) -> RunState:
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
        await emit(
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
        provider = provider_for(state)
        branch, sha = await provider.commit(workspace, message, amend=amend)
        diff, files = await provider.diff(workspace, state.get("base_sha"))
        await emit(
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

    async def publish(state: RunState) -> RunState:
        provider = provider_for(state)
        if not provider.supports_pull_requests or not state.get("repo"):
            return {}
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Publishing branch", {"phase": "publish"})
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
        await store.update_run(
            run_id,
            pr_url=pr.url,
            pr_number=pr.number,
            pr_state=pr.state,
        )
        await emit(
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

    async def pr_review(state: RunState) -> RunState:
        if not state.get("pr_number"):
            return {}
        if not settings.pr_review:
            return {"review_decision": PR_REVIEW_APPROVE}
        run_id = state["run_id"]
        await emit(
            run_id, "phase.started", "Waiting for review", {"phase": "pr_review"}
        )
        answer = interrupt(
            {
                "kind": "pr_review",
                "title": f"Review pull request #{state['pr_number']}",
                "question": (
                    f"PR #{state['pr_number']} is ready for review. Approve to merge "
                    "it, reject to close it, or leave it open for changes."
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
        await emit(
            run_id, "phase.finished", "Review received", {"phase": "pr_review"}
        )
        return {"review_decision": str(answer)}

    async def merge(state: RunState) -> RunState:
        number = state.get("pr_number")
        if not number:
            return {}
        run_id = state["run_id"]
        provider = provider_for(state)
        decision = str(state.get("review_decision") or "")
        if decision == PR_REVIEW_REJECT:
            await emit(run_id, "phase.started", f"Closing PR #{number}", {"phase": "merge"})
            pr = await provider.close_pull_request(state.get("repo"), int(number))
            await store.update_run(run_id, pr_state=pr.state or "closed")
            await emit(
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
        if decision != PR_REVIEW_APPROVE:
            summary = state.get("summary") or "Change implemented"
            await store.update_run(run_id, pr_state="open")
            await emit(
                run_id,
                "phase.finished",
                f"PR #{number} left open",
                {"phase": "merge", "merged": False, "pr_number": number},
            )
            return {"summary": f"{summary} (PR #{number} left open)"}

        await emit(run_id, "phase.started", f"Merging PR #{number}", {"phase": "merge"})
        merged_sha = await provider.merge_pull_request(
            state.get("repo"), int(number), title=state["task"].splitlines()[0][:72]
        )
        await store.update_run(run_id, pr_state="merged", merged_sha=merged_sha or None)
        await emit(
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

    async def done(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        try:
            await deps.agent.close_run(run_id)
        except Exception:  # noqa: BLE001 - never fail a finished run here
            await emit(
                run_id,
                "log",
                "Could not delete run conversations; next start retries",
                {"stream": "system"},
            )
        await emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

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

    def _delegate_rounds_exhausted(state: RunState) -> bool:
        """One role's delegate rounds passed the bound since the last commit.

        The per-role counters are the relay's own bound: an orchestrator
        that never chooses commit cannot loop the delegates forever. Each
        role gets the full bound's worth of rounds — the escalation fires
        only above it, on the call that past it. A clarifying question
        never counted, and the counters reset the moment the orchestrator
        chose commit.
        """
        return max(
            state.get("tester_rounds") or 0,
            state.get("implementer_rounds") or 0,
        ) > settings.attempts

    def after_tester(state: RunState) -> str:
        if state.get("view_violation"):
            return "escalation"
        if state.get("question"):
            return "clarify"
        # The relay's own bound: too many tester rounds since the last
        # commit parks the run on the human instead of looping forever.
        if _delegate_rounds_exhausted(state):
            return "escalation"
        # A conflict resolution round continues the rebase — a commit can
        # never bypass an unresolved conflict; the normal flow returns to
        # the orchestrator, carrying the round's report-back.
        return "rebase" if state.get("conflict_report") else "orchestrator"

    def after_implementer(state: RunState) -> str:
        if state.get("view_violation"):
            return "escalation"
        if state.get("question"):
            return "clarify"
        if _delegate_rounds_exhausted(state):
            return "escalation"
        # Exactly like the tester: a conflict resolution round continues
        # the rebase, and every other round reports back to the
        # orchestrator, which decides what happens next — including
        # committing the relay's work.
        return "rebase" if state.get("conflict_report") else "orchestrator"

    def after_clarify(state: RunState) -> str:
        """The answer returns to the asking role's own node."""
        return str(state.get("question_agent") or AgentRole.IMPLEMENTER)

    def after_gate(state: RunState, next_ok: str) -> str:
        if state.get("checks_unavailable"):
            return "escalation"
        if state.get("check_report"):
            if (state.get("attempts") or 0) >= settings.attempts:
                return "escalation"
            # A failed gate loops back to the orchestrator with its report.
            return "orchestrator"
        return next_ok

    def after_checks(state: RunState) -> str:
        return after_gate(state, "quality")

    def after_quality(state: RunState) -> str:
        return after_gate(state, "tests")

    def after_tests(state: RunState) -> str:
        return after_gate(state, "implementation_reviewer")

    def after_implementation_reviewer(state: RunState) -> str:
        """The verdict's exits: ask, publish, orchestrator, or escalate."""
        if state.get("question"):
            return "clarify"
        if state.get("protocol_breach"):
            return "escalation"
        if state.get("review_approved"):
            provider = provider_for(state)
            if provider.supports_pull_requests and state.get("repo"):
                return "publish"
            return "done"
        if (state.get("attempts") or 0) >= settings.attempts:
            return "escalation"
        return "orchestrator"

    def after_escalation(state: RunState) -> str:
        """Back to the breaching role, the gates, or the orchestrator; Cancel
        raised in the node."""
        return state.get("escalation_return") or "orchestrator"

    def after_rebase(state: RunState) -> str:
        """A stopped rebase goes to the orchestrator; a landed one to checks.

        Every conflict is an automatic attempt: once `attempts` is reached,
        the human decides via `escalation` instead of another delegate round.
        """
        if state.get("conflict_report"):
            if (state.get("attempts") or 0) >= settings.attempts:
                return "escalation"
            return "orchestrator"
        return "checks"

    def after_pr_review(state: RunState) -> str:
        return "merge" if state.get("pr_number") else "done"

    graph = StateGraph(RunState)
    for name, node in (
        ("prepare", prepare),
        ("orchestrator", orchestrator),
        ("tester", write_tests),
        ("clarify", clarify),
        ("implementer", implementer),
        ("commit", commit),
        ("rebase", rebase),
        ("checks", checks),
        ("quality", quality),
        ("tests", tests),
        ("implementation_reviewer", implementation_reviewer),
        ("escalation", escalation),
        ("publish", publish),
        ("pr_review", pr_review),
        ("merge", merge),
        ("done", done),
    ):
        graph.add_node(name, guarded(name, node))

    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "orchestrator")
    graph.add_conditional_edges(
        "orchestrator",
        after_orchestrator,
        {
            "clarify": "clarify",
            "tester": "tester",
            "implementer": "implementer",
            "commit": "commit",
            "escalation": "escalation",
        },
    )
    graph.add_conditional_edges(
        "tester",
        after_tester,
        {
            "clarify": "clarify",
            "escalation": "escalation",
            "rebase": "rebase",
            "orchestrator": "orchestrator",
        },
    )
    graph.add_conditional_edges(
        "implementer",
        after_implementer,
        {
            "clarify": "clarify",
            "escalation": "escalation",
            "rebase": "rebase",
            "orchestrator": "orchestrator",
        },
    )
    graph.add_conditional_edges(
        "clarify",
        after_clarify,
        {
            "orchestrator": "orchestrator",
            "tester": "tester",
            "implementer": "implementer",
            "implementation_reviewer": "implementation_reviewer",
        },
    )
    graph.add_edge("commit", "rebase")
    graph.add_conditional_edges(
        "rebase",
        after_rebase,
        {"orchestrator": "orchestrator", "escalation": "escalation", "checks": "checks"},
    )
    graph.add_conditional_edges(
        "checks",
        after_checks,
        {"orchestrator": "orchestrator", "escalation": "escalation", "quality": "quality"},
    )
    graph.add_conditional_edges(
        "quality",
        after_quality,
        {"orchestrator": "orchestrator", "escalation": "escalation", "tests": "tests"},
    )
    graph.add_conditional_edges(
        "tests",
        after_tests,
        {
            "orchestrator": "orchestrator",
            "escalation": "escalation",
            "implementation_reviewer": "implementation_reviewer",
        },
    )
    graph.add_conditional_edges(
        "implementation_reviewer",
        after_implementation_reviewer,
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
        after_escalation,
        {
            "orchestrator": "orchestrator",
            "implementation_reviewer": "implementation_reviewer",
            "rebase": "rebase",
        },
    )
    graph.add_edge("publish", "pr_review")
    graph.add_conditional_edges(
        "pr_review", after_pr_review, {"merge": "merge", "done": "done"}
    )
    graph.add_edge("merge", "done")
    graph.add_edge("done", END)

    return graph.compile(checkpointer=checkpointer)
