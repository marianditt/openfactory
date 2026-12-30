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
read-only orchestrator, which routes and relays only: its tasks organize,
extract, and sharpen what the prompt, the reports, and the implementation reviewer's
verdict already say — requirements, implementation, or tests are never the
hub's to invent; only the interface both delegates build on is. A round ends
with one message (ADR 0049): a `task` for the `tester` or the `implementer`,
which is that role's whole round-specific input, a `commit` — the relay's
completion signal, which the automation, never an agent, applies — or a
question to the human, whose answer returns to the orchestrator's own session.
Every agent that hands in nothing valid gets a second attempt in the same
session, then the human decides; nothing is ever guessed. A `commit` while
a rebase conflict is unresolved is never executed — the conflict must be
delegated and the stopped rebase continued first — and instead of failing
the run it escalates to the human at once, uncounted.

A delegate never asks the human. Its question goes to the orchestrator, which
knows the code, and stays open until the asker has its next task: a `commit`
before that is refused like any other invalid message. A question the
orchestrator cannot settle it asks the human itself.

Both delegates always report back: `tester` and `implementer` run only
when the orchestrator delegates to them, and every completed round returns
to `orchestrator` with its result — the summary and suspicions the agent
wrote, and the changed paths the factory derived from the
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
tests that would falsify a buggy implementation of its task — before any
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
its role view, or an agent that handed in nothing valid) and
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
never a rejection. A rejection names at least one problem and who has to
solve it. Approval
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

from ..agents.base import (
    AgentFailure,
    AgentResult,
    AgentRunner,
    AgentSend,
)
from ..checks import PRECOMMIT, PREPUSH, SETUP, GateRunner
from ..config import Settings
from ..connectors.github import GitHubError, issue_number
from ..connectors.repos import GitError, RebaseResult, RepoProvider, get_repo_provider
from ..events import EventRecorder
from ..factory_results import (
    DIFF,
    GATES,
    checks_result,
    conflict_result,
    count_problems,
    factory_result,
    quality_result,
    reference,
)
from ..languages import project_checks, unknown_apps
from ..layout import load_layout, parse_layout
from ..mentions import open_mentions, quoted
from ..messages import (
    Change,
    Commit,
    InvalidMessage,
    Message,
    Question,
    Result,
    Task,
    as_text,
    human_task,
    remarks_by_receiver,
)
from ..models import IMPLEMENT_AGENTS, AgentRole, CheckSpec, ViewViolation
from ..quality import QualityGate, QualityOutcome, get_quality_gate
from ..quality_exceptions import remaining_findings
from ..steps import ORDER, beside
from ..store import Store
from ..views import (
    inventory,
    inventory_changes,
    role_view,
)
from .escalation import Findings, continue_updates, escalation_case, escalation_payload
from .human import Asking, ask, decide, hear, heard, wait_until_unblocked, waits
from .nodes import (
    failed_round,
    finish_prepare,
    guarded,
    prepare_workspace,
    received,
    send_round,
)
from .state import RunState

# Choices offered by the `pr_review` interrupt. Decisions are deterministic
# actions, so the human answers with one of these exact strings — the cockpit
# renders them as buttons and the respond API refuses anything else. The graph
# compares them by equality; free text is never parsed into an action.
PR_REVIEW_APPROVE = "Approve and merge"
PR_REVIEW_REJECT = "Reject and close"
PR_REVIEW_CHOICES = [PR_REVIEW_APPROVE, PR_REVIEW_REJECT]
_PR_REVIEW_EFFECTS = {
    PR_REVIEW_APPROVE: "The pull request is merged.",
    PR_REVIEW_REJECT: "The pull request is closed without merging.",
}

# Which listed choices perform a destructive action. The cockpit styles
# exactly these as danger buttons — it never guesses from the label text.
PR_REVIEW_DESTRUCTIVE = [PR_REVIEW_REJECT]

# What every implementation review round consumes.
_REVIEWED: RunState = {"answers": [], "question": None, "question_agent": None}


def _gate_passed() -> RunState:
    return {"gate_result": None, "check_stage": None, "checks_unavailable": False}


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


# What a delegate's round leaves in state. `answers` are not its to read: what the
# human said waits there for the orchestrator.
_DELIVERED: RunState = {
    "question": None,
    "question_agent": None,
    "delegate": None,
    "delegate_task": None,
}
# What an orchestrator round that routes nowhere leaves in state.
_UNROUTED: RunState = {"answers": [], **_DELIVERED}


def _judge_routing(request: AgentSend) -> Callable[[Message], None]:
    """What makes the orchestrator's message valid in this state of the run."""
    asked = request.open_question

    def judge(message: Message) -> None:
        if not isinstance(message, Commit):
            return
        reasons = []
        if asked is not None:
            reasons.append(
                f"the {asked.from_}'s question is still open, so nothing can be committed: "
                f"answer it with a task for the {asked.from_}, or ask the human"
            )
        reasons += [
            f"the {role} does not know yet what the human said to it, so nothing can be "
            f"committed: pass it on in a task for the {role}"
            for role in request.to_pass_on
        ]
        if reasons:
            raise InvalidMessage(reasons)

    return judge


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
    return {**updates, "delegate": None, "conflict_ignored": True}


async def _emit_routed(emit, run_id: str, message: Task | Commit) -> None:
    data: dict = {"phase": "orchestrator", "status": "done"}
    if isinstance(message, Task):
        data |= {"delegate": message.to, "brief": as_text(message)}
    else:
        data |= {
            "delegate": "commit",
            "commit": {
                "message": "\n".join(message.message),
                "version": message.version,
                "title": message.title,
                "description": "\n".join(message.description),
            },
        }
    await emit(run_id, "phase.finished", f"Routed to {data['delegate']}", data)


def _derived_changes(workspace: Path, before: dict[str, str]) -> list[Change]:
    """What a delegate's round changed; the agent never reports it itself."""
    after = inventory(workspace)
    return [
        Change(
            path=path,
            change="added" if path not in before
            else "deleted" if path not in after
            else "modified",
        )
        for path in inventory_changes(before, after)
    ]


async def _refuse_outside_view(
    emit, state: RunState, role: AgentRole, changes: list[Change]
) -> RunState | None:
    """The barrier's backstop on real file changes; None when all are allowed.

    A change outside the role's view is never accepted: the round is uncounted
    and escalates to the human at once.
    """
    # Parse-only, never the full validation: `prepare` already judged the tree,
    # and this re-read happens while the run itself is changing it.
    offenders, bounds = _view_offenders(
        Path(state["workspace"]), role, [change.path for change in changes]
    )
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


@dataclass
class GraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    agent: AgentRunner
    # The read-only orchestrator whose tasks and commits drive
    # every round; one persistent session per (run, agent), like every role.
    orchestrator: AgentRunner
    # The tester whose falsifying tests are written from the orchestrator's
    # task, before any implementation exists; one persistent session per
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


def _count_round(state: RunState, gate: str, result: Result) -> RunState:
    """Count a failed gate round as an attempt, unless it made progress.

    Progress is fewer problems than this gate has ever had in this run, so it
    ends by itself: at some point nothing is left, or nothing gets better.
    """
    fewest = state.get("fewest_problems") or {}
    problems = count_problems(result)
    progress = problems < fewest.get(gate, 0)
    attempts = state.get("attempts") or 0
    return {
        "attempts": attempts if progress or state.get("gate_rerun") else attempts + 1,
        "fewest_problems": {**fewest, gate: min(problems, fewest.get(gate, problems))},
    }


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


def _round_start(state: RunState, workspace: Path) -> dict[str, str]:
    """The workspace before this round, also when it is repeated."""
    return state.get("round_baseline") or inventory(workspace)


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


def _pr_title(state: RunState, order: Commit | None) -> str:
    """The orchestrator's title; without its order the task's first line."""
    return order.title if order else state["task"].strip().splitlines()[0][:72]


def _pr_body(state: RunState, order: Commit | None) -> str:
    """The PR body the workflow writes — the agent never authors it.

    The orchestrator's commit message supplies the pull request's
    description and its version impact; the issue-driven closing reference
    and the factory's signature are workflow behavior no agent choice can
    drop. A run without one falls back to the
    run summary, as the body always did.
    """
    parts: list[str] = []
    if order:
        parts.append("\n".join(order.description))
        parts.append(f"Version impact: {order.version}")
    elif state.get("summary"):
        parts.append(str(state["summary"]))
    number = issue_number(state.get("issue"))
    if number:
        parts.append(f"Closes #{number}")
    parts.append("_Generated by OpenFactory._")
    return quoted("\n\n".join(parts))


def _agent_round(fn):
    """A round that ends without pausing leaves no pause behind."""

    @functools.wraps(fn)
    async def node(self, state: RunState) -> RunState:
        return {
            "blocked": None,
            "round_baseline": None,
            "gate_rerun": False,
            **await fn(self, state),
        }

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

    def _result(self, state: RunState, status: str, summary: str, **facts: list) -> Result:
        number = self.store.steps.number(state["run_id"])
        return factory_result(number, status, summary, **facts)

    def _finish(self, state: RunState, status: str, summary: str, **facts: list) -> str:
        """Leave the result of a step of the factory; its file."""
        return self.store.steps.put(state["run_id"], self._result(state, status, summary, **facts))

    def _finish_with(self, state: RunState, result: Result, diff: str) -> str | None:
        """Leave a result with the run's whole diff beside it; the diff's file, if there is any."""
        file = self.store.steps.put(state["run_id"], result, {DIFF: diff} if diff else None)
        return beside(file, DIFF) if diff else None

    def _message(self, state: RunState, key: str) -> Message | None:
        """The message whose file `state` names under `key`."""
        file = state.get(key)
        return self.store.steps.message(state["run_id"], file) if file else None

    def _received(self, state: RunState, *files: str | None) -> dict[str, Message]:
        """What an agent works on: the human's order, and the messages in `files`."""
        return received(self.store.steps, state["run_id"], ORDER, *files)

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
        # the human's order. Only text crosses toward the session, and a
        # provider that cannot resolve the reference fails the run here
        # instead of silently downgrading it to the short task label.
        order = state["task"]
        if state.get("issue"):
            order = await provider.issue_content(state.get("repo"), state.get("issue"))
            await self.emit(
                run_id,
                "log",
                "Loaded selected issue as prompt",
                {"stream": "system", "phase": "prepare", "issue": state.get("issue")},
            )
        updates: RunState = {"workspace": str(workspace), "base_sha": base_sha}
        self.store.steps.order(run_id, human_task(order))
        return await finish_prepare(self.store, self.emit, state, updates, provider)

    @_agent_round
    async def orchestrator(self, state: RunState) -> RunState:
        """One orchestrator round: a question, a task, or the commit.

        Every failure loop and every entry point arrives here: the initial
        task, a failed gate's raw report, an implementation reviewer's rejection,
        or a stopped rebase's conflict report — plus, after every delegate
        round, that delegate's result. The orchestrator alone sees
        those raw inputs; its message replaces them in state, so only the
        task crosses into the chosen delegate's session, and only the
        commit order toward `commit`. Its listing
        is the full view, recomputed from the live workspace every round,
        so it sees the code base as it stands — including the tester's and
        the implementer's changes. A `commit` while a rebase conflict is
        unresolved is never executed — the round is uncounted and escalates
        to the human at once.
        """
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Routing round", {"phase": "orchestrator"})
        request = self._orchestrator_request(state)
        result = await send_round(
            self.deps.orchestrator,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=request,
            judge=_judge_routing(request),
        )
        if isinstance(result, AgentFailure):
            return self._not_routed(result)
        file = self.store.steps.put(run_id, result)
        if isinstance(result, Question):
            return {**_UNROUTED, **await self._waiting(run_id, "orchestrator", result, file)}
        assert isinstance(result, Task | Commit)
        return await self._route(state, result, file)

    @staticmethod
    def _not_routed(failure: AgentFailure) -> RunState:
        updates = failed_round(failure)
        # The session has the answer already; a blocked round never saw it.
        return updates if updates.get("blocked") else {**_UNROUTED, **updates}

    def _orchestrator_request(self, state: RunState) -> AgentSend:
        workspace, run_id = Path(state["workspace"]), state["run_id"]
        steps = self.store.steps
        # The work is about the last failed gate until one passes, so its files
        # are listed for every round, also for a model that takes over.
        gate = list(steps.results(run_id, *GATES).items())[-1:]
        return AgentSend(
            received=self._received(
                state,
                state.get("delegate_result"),
                state.get("open_question"),
                state.get("review_result"),
                state.get("conflict"),
                *(file for file, result in gate if result.status == "failed"),
                *steps.with_questions(
                    run_id, [*(state.get("answers") or []), *self._unheard(run_id)]
                ),
            ),
            changed_before_asking=state.get("changed_before_asking") or [],
            workspace=workspace,
            run_id=run_id,
            checks=project_checks(workspace),
        )

    def _unheard(self, run_id: str) -> list[str]:
        """What the human said to an agent of the relay that has not reached it."""
        relay = (AgentRole.ORCHESTRATOR, AgentRole.TESTER, AgentRole.IMPLEMENTER)
        return open_mentions(self.store.steps, run_id, *relay)

    async def _waiting(
        self, run_id: str, phase: str, question: Question, file: str
    ) -> RunState:
        """Close a phase on a role's question."""
        await self.emit(
            run_id,
            "phase.finished",
            "Waiting for clarification",
            {"phase": phase, "status": "question"},
        )
        return {"question": file, "question_agent": question.from_}

    async def _route(self, state: RunState, message: Task | Commit, file: str) -> RunState:
        """Apply what the orchestrator decided."""
        run_id = state["run_id"]
        asked = self._message(state, "open_question")
        answered = asked is not None and isinstance(message, Task) and asked.from_ == message.to
        updates: RunState = {
            "answers": [],
            "question": None,
            "question_agent": None,
            "delegate": message.to if isinstance(message, Task) else "commit",
            "delegate_task": file if isinstance(message, Task) else None,
            # What this round worked on is spent: the session keeps the
            # conversation, and only the task rides into the next delegate.
            "gate_result": None,
            "check_stage": None,
            "review_result": None,
            "delegate_result": None,
            # A task for the asker is the answer to its question.
            "open_question": None if answered else state.get("open_question"),
            "view_violation": None,
            # `conflict` stays in state through the delegate's resolution
            # round: `after_implementer` / `after_tester` use it to route back to
            # `rebase`, which continues the stopped rebase and clears it.
            # Delegates never receive the result of the rebase — only the task.
        }
        if isinstance(message, Commit):
            if state.get("conflict"):
                return await _refuse_commit(self.emit, run_id, updates)
            # The relay's completion signal: the per-role delegate counters
            # measured rounds since the last commit, so they reset here —
            # the next cycle starts its own count.
            updates |= {
                "commit_order": file,
                "summary": message.title,
                "tester_rounds": 0,
                "implementer_rounds": 0,
            }
        await _emit_routed(self.emit, run_id, message)
        return updates

    @_agent_round
    async def write_tests(self, state: RunState) -> RunState:
        """One testing round: a question, or the falsifying tests.

        The tester writes the tests that would falsify a buggy implementation
        of the orchestrator's task — before any implementation exists, from
        that task alone, at the paths the layout manifest declares as tests.
        """
        await self.emit(state["run_id"], "phase.started", "Writing tests", {"phase": "tester"})
        checks = project_checks(Path(state["workspace"]))
        return await self._delegate_round(state, self.deps.tester, "Tests ready", checks)

    async def _delegate_round(
        self, state: RunState, runner: AgentRunner, ready: str, checks: list[CheckSpec]
    ) -> RunState:
        """One round of a delegate, which always reports back to the orchestrator.

        A question goes to the orchestrator, whose next task answers it in
        this same session. The round's changed files are never the agent's
        to report: they are derived from the workspace before and after the
        round, and one outside the role's view is never accepted and escalates
        to the human at once, with nothing counted. A round that only asks is
        guarded the same way, so a rogue write before the question cannot
        slip through.
        """
        run_id, role = state["run_id"], runner.agent
        workspace = Path(state["workspace"])
        before = _round_start(state, workspace)
        result = await send_round(
            runner,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=AgentSend(
                received=self._received(state, state.get("delegate_task")),
                workspace=workspace,
                run_id=run_id,
                unfinished=inventory_changes(before, inventory(workspace)),
                checks=checks,
            ),
        )
        if isinstance(result, AgentFailure):
            return failed_round(result, before)
        changes = _derived_changes(workspace, before)
        if refused := await _refuse_outside_view(self.emit, state, role, changes):
            return refused
        if isinstance(result, Question):
            return await self._delegate_asked(state, result, changes)
        assert isinstance(result, Result)
        return await self._delegate_done(
            state, result.model_copy(update={"changes": changes}), ready
        )

    async def _delegate_asked(
        self, state: RunState, question: Question, changes: list[Change]
    ) -> RunState:
        """A delegate's question: the orchestrator's to answer, never the human's."""
        run_id = state["run_id"]
        await self.emit(
            run_id,
            "phase.finished",
            "Asked the orchestrator",
            {"phase": question.from_, "status": "question", "question": as_text(question)},
        )
        return {
            **_DELIVERED,
            "open_question": self.store.steps.put(run_id, question),
            "changed_before_asking": [change.path for change in changes],
            **_counted(state, AgentRole(question.from_)),
        }

    async def _delegate_done(self, state: RunState, result: Result, ready: str) -> RunState:
        run_id = state["run_id"]
        data = {"phase": result.from_, "status": "done", "summary": as_text(result)}
        updates: RunState = {
            **_DELIVERED,
            "delegate_result": self.store.steps.put(run_id, result),
            **_counted(state, AgentRole(result.from_)),
        }
        if result.from_ == AgentRole.TESTER:
            data["tests"] = [change.path for change in result.changes]
        else:
            updates["summary"] = "\n".join(result.summary)
        await self.emit(run_id, "phase.finished", ready, data)
        return updates

    async def clarify(self, state: RunState) -> RunState:
        """Relay one role's question to the human, tagged for its return.

        The payload names who asked (`agent`) and where the answer returns
        (`return_to`) — the same value, since every agent node is named for
        its role — so the cockpit can say whose session the human is talking
        to; the routing itself reads `question_agent`, which the checkpoint
        carries across the pause.
        """
        if blocked := state.get("blocked"):
            return await wait_until_unblocked(self.store, state, blocked)
        run_id, steps = state["run_id"], self.store.steps
        question = self._message(state, "question")
        assert isinstance(question, Question)
        steps.receive(run_id, [str(state["question"])])
        await self.emit(run_id, "phase.started", "Clarification needed", {"phase": "clarify"})
        file, answer = hear(
            steps,
            run_id,
            question,
            {
                "kind": "clarify",
                "title": f"The {AgentRole(question.from_).label} needs a clarification",
                "question": as_text(question),
                "agent": question.from_,
                "return_to": question.from_,
                "agents": IMPLEMENT_AGENTS,
            },
        )
        await self.emit(run_id, "phase.finished", "Clarified", {"phase": "clarify"})
        return heard(state, file, answer)

    @_agent_round
    async def implementer(self, state: RunState) -> RunState:
        """One implementing round: a question, or the code change.

        The implementer codes from the orchestrator's task alone,
        behind the information barrier: every declared test path is outside
        its view, and the commands that judge its work are not named to it.
        """
        await self.emit(state["run_id"], "phase.started", "Implementing", {"phase": "implementer"})
        return await self._delegate_round(state, self.deps.agent, "Implementation ready", [])

    async def rebase(self, state: RunState) -> RunState:
        """Move the one run commit onto the latest base before the gates.

        Runs immediately after `commit`, always: the quality gate judges every
        project, with or without checks. A stopped rebase hands
        its result with the conflicts to `orchestrator`, which delegates resolution to the tester, the implementer, or both;
        each resolution round returns here to continue the rebase. A conflict
        is one automatic attempt on the shared `attempts` counter.
        """
        workspace = Path(state["workspace"])
        provider = self.provider_for(state)
        report = (
            await provider.continue_rebase(workspace, state.get("repo"))
            if state.get("conflict")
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
        run_id, steps = state["run_id"], self.store.steps
        result = conflict_result(steps.number(run_id), report)
        return {"conflict": steps.put(run_id, result), "attempts": attempts}

    async def _rebase_landed(
        self, state: RunState, provider: RepoProvider, report: RebaseResult
    ) -> RunState:
        run_id = state["run_id"]
        phase = "rebase"
        pending = state.get("conflict")
        updates, diff, changes = await self._persist_move(state, provider, report)
        updates["conflict"] = None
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
        result = self._result(
            state,
            "skipped" if report.status == "noop" else "ok",
            message,
            changes=changes,
            references=reference("base", report.base_sha) + reference("commit", report.head_sha),
        )
        file = self._finish_with(state, result, diff)
        if "changed_files" in updates:
            updates["diff"] = file
        return updates

    async def _persist_move(
        self, state: RunState, provider: RepoProvider, result: RebaseResult
    ) -> tuple[RunState, str, list[Change]]:
        """Record a landed move: refreshed base, rewritten commit, diff metadata.

        A landed rebase reports the base it moved onto and where the run
        branch now sits. The refreshed `base_sha` is what every later diff —
        the commit's, the API's — is computed from, so it is persisted to the
        store right away. Since the rebase runs after `commit`, it always
        rewrites the run commit: the stale `commit_sha` is replaced and the
        committed diff metadata is recomputed against the moved base, so
        nothing recorded about the run points at a commit that no longer
        exists. The new diff and its changes are returned beside the updates.
        """
        run_id = state["run_id"]
        workspace = Path(state["workspace"])
        base = result.base_sha
        head = result.head_sha
        old_base = state.get("base_sha")
        old_commit = state.get("commit_sha")
        base_moved = bool(base and base != old_base)
        rewritten = bool(old_commit and head and head != old_commit)
        diff, changes = "", []
        if not base_moved and not rewritten:
            return {}, diff, changes
        updates: RunState = {}
        store_fields: dict = {}
        if base_moved:
            updates["base_sha"] = base
            store_fields["base_sha"] = base
        if rewritten:
            updates["commit_sha"] = head
            store_fields["commit_sha"] = head
            diff, changes = await provider.diff(workspace, base or old_base)
            updates["changed_files"] = [change.path for change in changes]
        await self.store.update_run(run_id, **store_fields)
        # No log line here: the phase's finish reports the move with its SHAs.
        return updates, diff, changes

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
            self._finish(state, "skipped", "The run changed nothing")
            return _gate_passed()

        await self.emit(run_id, "phase.started", "Checking code quality", {"phase": "quality"})
        outcome = await self.quality_gate.run(
            workspace, run_id=run_id, emit=functools.partial(self.emit, run_id)
        )
        outcome = await _apply_exceptions(self.store, state, outcome)
        result = quality_result(self.store.steps.number(run_id), outcome)
        file = self.store.steps.put(run_id, result)
        if outcome.passed:
            await self.emit(
                run_id,
                "phase.finished",
                "Quality passed",
                {"phase": "quality", "passed": True, "failed": [], "report": file},
            )
            return _gate_passed()
        return await self._quality_failed(state, result, file)

    async def _quality_failed(self, state: RunState, result: Result, file: str) -> RunState:
        run_id = state["run_id"]
        unavailable = result.status == "unavailable"
        counted = {} if unavailable else _count_round(state, "quality", result)
        attempts = counted.get("attempts", state.get("attempts") or 0)
        await self.emit(
            run_id,
            "phase.finished",
            "Quality gate could not run" if unavailable else "Quality failed",
            {
                "phase": "quality",
                "passed": False,
                "failed": ["quality"],
                "attempts": attempts,
                "report": file,
                "findings": len(result.problems),
                "unavailable": unavailable,
            },
        )
        return {
            "gate_result": file,
            "check_stage": "quality",
            "checks_unavailable": unavailable,
            **counted,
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
            self._finish(state, "skipped", "OpenFactory found nothing to run")
            return await self._no_checks(run_id, phase)

        if not await self._repo_touched(state, self.provider_for(state)):
            await self.emit(
                run_id,
                "phase.finished",
                "Checks skipped: no repository changes",
                {"phase": phase, "skipped": True, "reason": "repo_not_touched"},
            )
            self._finish(state, "skipped", "The run changed nothing")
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
        result, files = checks_result(self.store.steps.number(run_id), outcome)
        file = self.store.steps.put(run_id, result, files)
        if outcome.passed:
            await self.emit(
                run_id,
                "phase.finished",
                "Checks passed",
                {"phase": phase, "passed": True, "failed": [], "report": file},
            )
            return _gate_passed()
        return await self._gate_failed(state, stage, result, file)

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
        self, state: RunState, stage: str, result: Result, file: str
    ) -> RunState:
        run_id = state["run_id"]
        phase = "checks" if stage == PRECOMMIT else "tests"
        unavailable = result.status == "unavailable"
        counted = {} if unavailable else _count_round(state, phase, result)
        attempts = counted.get("attempts", state.get("attempts") or 0)
        await self.emit(
            run_id,
            "phase.finished",
            "Checks could not start" if unavailable else "Checks failed",
            {
                "phase": phase,
                "passed": False,
                "failed": [item.name for item in result.commands if not item.succeeded],
                "attempts": attempts,
                "report": file,
            },
        )
        # A failing gate loops back to the orchestrator, which reads the step's
        # files. State names the result and never carries its content.
        return {
            "gate_result": file,
            # The stage, not the phase name: escalation uses it to name the
            # failing gate in its origin.
            "check_stage": stage,
            "checks_unavailable": unavailable,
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
        the human answered in this run, whichever agent asked. No task or
        report enters its session. A question
        pauses through `clarify` and the answer returns to this same session;
        asking is never a rejection. The verdict is binary: approval
        publishes, and a rejection re-enters `orchestrator`,
        counting as one attempt on the shared counter.
        """
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Agent review", {"phase": "implementation_reviewer"})
        result = await self._send_review(state)
        if isinstance(result, AgentFailure):
            updates = failed_round(result)
            return updates if updates.get("blocked") else {**_REVIEWED, **updates}
        file = self.store.steps.put(run_id, result)
        if isinstance(result, Question):
            asked = await self._waiting(run_id, "implementation_reviewer", result, file)
            return {"answers": [], **asked}
        assert isinstance(result, Result)
        if result.status == "ok":
            await self.emit(
                run_id,
                "phase.finished",
                "Approved",
                {
                    "phase": "implementation_reviewer",
                    "approved": True,
                    "summary": as_text(result),
                },
            )
            return {**_REVIEWED, "review_approved": True, "review_result": None}
        return await self._reject_review(state, result, file)

    async def _send_review(self, state: RunState) -> AgentResult:
        run_id, steps = state["run_id"], self.store.steps
        said = steps.with_questions(run_id, steps.answers(run_id))
        return await send_round(
            self.deps.implementation_reviewer,
            functools.partial(self.emit, run_id),
            steps=steps,
            request=AgentSend(
                received=self._received(state, *said),
                diff=state.get("diff"),
                workspace=Path(state["workspace"]),
                run_id=run_id,
                checks=project_checks(Path(state["workspace"])),
            ),
        )

    async def _reject_review(self, state: RunState, verdict: Result, file: str) -> RunState:
        run_id = state["run_id"]
        attempts = (state.get("attempts") or 0) + 1
        await self.emit(
            run_id,
            "phase.finished",
            "Rejected",
            {
                "phase": "implementation_reviewer",
                "approved": False,
                "summary": "\n".join(verdict.summary),
                "feedback": remarks_by_receiver(verdict),
                "attempts": attempts,
            },
        )
        return {
            **_REVIEWED,
            "review_approved": False,
            "review_result": file,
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
        gate, conflict, verdict = (
            self._message(state, key) for key in ("gate_result", "conflict", "review_result")
        )
        case = escalation_case(
            state, self.settings.attempts, Findings(gate, conflict, verdict)
        )
        about = [state.get(key) for key in ("gate_result", "conflict", "review_result")]
        self.store.steps.receive(run_id, [file for file in about if file])
        payload = {**escalation_payload(case, gate), "agents": IMPLEMENT_AGENTS}
        file, answer = await decide(self.store, self.emit, run_id, case, payload)
        return {**heard(state, file, answer), **continue_updates(state, case.origin, answer)}

    async def commit(self, state: RunState) -> RunState:
        """Commit the relay's work — the tester's and the implementer's files.

        Reached only through the orchestrator's `commit` message, which the automation applies: its text
        rides the git commit (a fix cycle amends the single run commit
        with a fresh message), and its version impact is recorded here.
        The pull request's title and description ride on to `publish`.
        """
        run_id = state["run_id"]
        amend = bool(state.get("commit_sha"))
        order = self._commit_order(state)
        message = "\n".join(order.message) if order else f"OpenFactory: {state['task'][:60]}"
        await self.emit(
            run_id,
            "phase.started",
            "Amending" if amend else "Committing",
            {
                "phase": "commit",
                "amend": amend,
                **({"version": order.version} if order else {}),
            },
        )
        workspace = Path(state["workspace"])
        provider = self.provider_for(state)
        branch, sha = await provider.commit(workspace, message, amend=amend)
        diff, changes = await provider.diff(workspace, state.get("base_sha"))
        files = [change.path for change in changes]
        result = self._result(
            state,
            "ok",
            f"{'Amended' if amend else 'Committed'}: {message}",
            changes=changes,
            references=reference("branch", branch) + reference("commit", sha),
        )
        diff_file = self._finish_with(state, result, diff)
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
                **({"version": order.version} if order else {}),
                "files": files,
                "diff": diff[:200_000],
            },
        )
        return {
            "branch": branch,
            "commit_sha": sha,
            "changed_files": files,
            "diff": diff_file,
            # `publish` reads the order too, but no routing decision outlives
            # the node that executed it.
            "delegate": None,
        }

    def _commit_order(self, state: RunState) -> Commit | None:
        """How the orchestrator wants the work committed and proposed."""
        order = self._message(state, "commit_order")
        if not isinstance(order, Commit):
            return None
        self.store.steps.receive(state["run_id"], [str(state["commit_order"])])
        return order

    async def publish(self, state: RunState) -> RunState:
        provider = self.provider_for(state)
        if not provider.supports_pull_requests or not state.get("repo"):
            self._finish(state, "skipped", "The project has no pull requests")
            return {}
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Publishing branch", {"phase": "publish"})
        order = self._commit_order(state)
        title = _pr_title(state, order)
        pr = await provider.publish(
            Path(state["workspace"]),
            repo_ref=state.get("repo"),
            title=title,
            body=_pr_body(state, order),
        )
        if pr is None:
            self._finish(state, "skipped", "No pull request was opened")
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
        self._finish(
            state,
            "ok",
            f"Opened pull request {pr.number}: {title}",
            references=reference("branch", state.get("branch"))
            + reference("commit", state.get("commit_sha"))
            + reference("pull_request", pr.number, url=pr.url, state=pr.state),
        )
        return {
            "pr_url": pr.url,
            "pr_number": pr.number,
            "pr_state": pr.state,
        }

    async def pr_review(self, state: RunState) -> RunState:
        if not state.get("pr_number"):
            self._finish(state, "skipped", "There is no pull request")
            return {}
        if not self.settings.pr_review:
            self._finish(state, "skipped", "Your settings merge without a review")
            return {"review_decision": PR_REVIEW_APPROVE}
        run_id = state["run_id"]
        await self.emit(
            run_id, "phase.started", "Waiting for review", {"phase": "pr_review"}
        )
        _, answer = ask(
            self.store.steps,
            run_id,
            Asking(
                topic="pull_request",
                question="Approve to merge it, or reject to close it.",
                reason=f"PR #{state['pr_number']} is ready for review.",
                choices=_PR_REVIEW_EFFECTS,
                payload={
                    "kind": "pr_review",
                    # Their work is over.
                    "agents": [],
                    "title": f"Review pull request #{state['pr_number']}",
                    "pr_url": state.get("pr_url"),
                    "pr_number": state.get("pr_number"),
                    "branch": state.get("branch"),
                    "commit_sha": state.get("commit_sha"),
                    "summary": state.get("summary"),
                    "destructive": list(PR_REVIEW_DESTRUCTIVE),
                },
            ),
        )
        await self.emit(
            run_id, "phase.finished", "Review received", {"phase": "pr_review"}
        )
        return {
            "review_decision": answer.choice,
            "review_remark": "\n".join(answer.text) or None,
        }

    async def merge(self, state: RunState) -> RunState:
        number = state.get("pr_number")
        if not number:
            self._finish(state, "skipped", "There is no pull request")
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
            await provider.comment_on_pull_request(state.get("repo"), int(number), quoted(remark))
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
        self._finish(
            state,
            "ok",
            f"Merged pull request {number}",
            references=reference("commit", merged_sha)
            + reference("pull_request", number, url=state.get("pr_url"), state="merged"),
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
        self._finish(
            state,
            "ok",
            f"Closed pull request {number} without merging",
            references=reference(
                "pull_request", number, url=state.get("pr_url"), state="closed"
            ),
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
        self._finish(state, "ok", state.get("summary") or "The run is finished")
        await self.emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    @staticmethod
    def after_orchestrator(state: RunState) -> str:
        """The hub's exits: ask, either delegate, commit — or the commit the
        graph refused because a conflict is unresolved, or an unusable
        decision, both of which go straight to the human, uncounted."""
        if waits(state):
            return "clarify"
        if state.get("conflict_ignored") or state.get("protocol_breach"):
            return "escalation"
        return state.get("delegate") or "implementer"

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
        if state.get("view_violation") or state.get("protocol_breach"):
            return "escalation"
        # Not the delegate's own question: no account can run its round.
        if waits(state):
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
        return "rebase" if state.get("conflict") else "orchestrator"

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
        if state.get("gate_result"):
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
        """The verdict's exits: ask, publish, orchestrator, or escalate.

        Nothing is published while the human's words have not reached an agent.
        """
        if waits(state):
            return "clarify"
        if state.get("protocol_breach"):
            return "escalation"
        if state.get("review_approved"):
            if self._unheard(state["run_id"]):
                return "orchestrator"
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
        if state.get("conflict"):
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
            "tester": "tester",
            "implementer": "implementer",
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
