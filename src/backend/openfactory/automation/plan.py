"""The plan workflow graph: an interview that ends in filed issues.

    prepare → interview → plan_reviewer → confirm → (revise | file) → done
                  ⇅              ⇅
                 ask            ask

The planner agent interviews the human — one question per round — until it can
state the problem; then it proposes a plan: a titled goal, a brief numbered
outline, and one item per step. The read-only plan reviewer judges every
proposal against the readiness criteria. A rejection returns its feedback to
the planner's session, which interviews again; only an approved proposal
reaches the `confirm` decision, where the human agrees that *both* sides are
done refining before anything leaves the factory. Choosing to refine more asks
what should change (free text) and re-enters the interview. A plan reviewer
verdict that stays unusable after one correction, or rejections reaching the
`attempts` bound, park the run on the human (`escalation`).

Everything with side effects happens after its interrupt: filing runs
strictly once the human confirmed, so a resume never files an issue twice.
Each item becomes one tracker issue with the fixed body of
`openfactory.plan_issues` and a tracker-safe label derived from the goal title
as the grouping label. An item without acceptance criteria is never filed and
fails the filing run.
Issues are created through the pluggable issue-tracker connector — the
graph never talks to GitHub directly, so Jira/Azure-style connectors can
register later without touching this file.
"""

from __future__ import annotations

import functools
from dataclasses import dataclass
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentRole,
    AgentRunner,
    AgentSend,
)
from ..config import Settings
from ..connectors.issues import IssueTrackerError, get_issue_tracker
from ..connectors.repos import get_repo_provider
from ..events import EventRecorder
from ..models import (
    GATE_CANCEL,
    GATE_CHOICES,
    GATE_DESTRUCTIVE,
    EscalationOrigin,
    IssueLink,
    PlanProposal,
    PlanReviewFeedback,
    ProtocolBreach,
)
from ..plan_issues import has_acceptance_criteria, issue_body
from ..store import Store
from .graph import (
    failed_round,
    send_validated_round,
    validated_decision,
    wait_until_unblocked,
)
from .nodes import (
    RunCancelled,
    choice_and_remark,
    finish_prepare,
    guarded,
    joined_remarks,
    prepare_workspace,
)
from .state import RunState

# Choices offered by the `confirm` decision. The human answers with one of
# these exact strings — the cockpit renders them as buttons and the respond
# API refuses anything else. Nothing here is destructive: filing creates
# issues, and refusing to file destroys nothing.
PLAN_FILE = "File the issues"
PLAN_REVISE = "Keep refining"
PLAN_CHOICES = [PLAN_FILE, PLAN_REVISE]
PLAN_DESTRUCTIVE: list[str] = []

# How the planner hears what the human said about its proposal.
_FEEDBACK = "The human reviewed the proposed plan and said: "

# How much of each contribution the confirm question carries.
_BODY_IN_QUESTION = 400
_DETAIL_IN_QUESTION = 2000


@dataclass
class PlanGraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    planner: AgentRunner
    # The read-only judge of every proposal before the human sees it.
    plan_reviewer: AgentRunner


def _proposal_of(result: AgentDone) -> PlanProposal:
    """The planner's validated proposal; the result protocol is a contract.

    `AgentResultDone` already validated `PlanProposal` as a whole when the
    planner's result was parsed, so a malformed item never silently drops a
    step from the plan.
    """
    proposal = result.payload.proposal
    if proposal is None:
        raise RuntimeError(
            "the planner returned no usable plan proposal; the result "
            "protocol requires goal_title, plan, and shaped items "
            f"(summary: {result.payload.summary or result.text or 'none'})"
        )
    return proposal


def _plan_question(proposal: PlanProposal, repo: str | None) -> str:
    """Render the proposed plan for the confirm decision (plain text)."""
    lines = [
        f"Goal: {proposal.goal_title}",
        "",
        "Plan:",
        proposal.plan.strip(),
        "",
        f"{len(proposal.items)} issue(s), one per plan step:",
    ]
    for index, item in enumerate(proposal.items, start=1):
        lines.append(f"{index}. {item.title}")
        lines.append(f"   {item.contribution[:_BODY_IN_QUESTION]}")
    where = repo or "the default repository"
    lines.append("")
    lines.append(f"File them on {where}?")
    return "\n".join(lines)


def _escalation_case(state: RunState) -> tuple[EscalationOrigin, str, str, str]:
    """What the human decides about: origin, title, question, and, should
    they cancel, why the run ended."""
    breach = state.get("protocol_breach")
    if breach is not None:
        role = AgentRole(breach.role).label
        detail = breach.detail[:_DETAIL_IN_QUESTION]
        return (
            EscalationOrigin.PROTOCOL_BREACH,
            f"The {role} could not make a valid decision",
            f"The {role} returned an unusable result even after one "
            "correction round. No decision was guessed. Continue with "
            f"the {role}, or cancel the run?\n\n{detail}",
            f"the {role} could not satisfy the result protocol:\n{detail}",
        )
    rejections = state.get("plan_rejections") or 0
    detail = (state.get("plan_feedback") or "")[:_DETAIL_IN_QUESTION]
    return (
        EscalationOrigin.PLAN_REVIEWER,
        "The plan reviewer keeps rejecting",
        f"The plan reviewer rejected the plan {rejections} time(s). "
        f"Continue with the planner, or cancel the run?\n\n{detail}",
        f"the plan reviewer rejected the plan {rejections} time(s):\n{detail}",
    )


def _logged(state: RunState, entry: str) -> list[str]:
    """The interview so far with one more entry, for the plan reviewer."""
    return [*(state.get("interview_log") or []), entry]


def _heard(state: RunState, remark: str | None) -> RunState:
    """A remark beside a decision: for the next agent, and for the plan reviewer."""
    if remark is None:
        return {}
    return {
        "answer": joined_remarks(state.get("answer"), remark),
        "interview_log": _logged(state, f"Remark: {remark}"),
    }


class _Filing:
    """The issues of one confirmed plan, as they get filed."""

    def __init__(self, tracker, state: RunState, label: str | None) -> None:
        self.tracker = tracker
        self.repo = state.get("repo")
        self.proposal = state.get("plan_proposal")
        self.remark = state.get("plan_remark")
        self.label = label
        self.links: list[IssueLink] = []
        self.failures: list[str] = []
        self.rejected = 0
        # The label warning of the issue filed last.
        self.warning: str | None = None

    async def file(self, step: int, item) -> IssueLink | None:
        title = item.title.strip()
        if not has_acceptance_criteria(item):
            self.failures.append(f"{title}: not filed, it has no acceptance criteria")
            return None
        try:
            created = await self.tracker.create_issue(
                self.repo,
                title=title,
                body=issue_body(self.proposal, step, item, self.remark),
                label=self.label,
            )
        except IssueTrackerError as exc:
            self.rejected += 1
            self.failures.append(f"{title}: {exc}")
            return None
        link = IssueLink(
            title=created.title or title,
            url=created.url,
            number=created.number,
            label=created.label or self.label,
        )
        self.links.append(link)
        self.warning = getattr(created, "label_warning", None)
        return link

    def check(self, total: int) -> None:
        """A `RuntimeError` naming every issue that was not filed."""
        if not self.failures:
            return
        filed = ", ".join(link.url for link in self.links) or "none"
        lead = (
            "the issue tracker rejected"
            if self.rejected == len(self.failures)
            else "could not file"
        )
        raise RuntimeError(
            f"{lead} {len(self.failures)} of {total} "
            f"issue(s) (filed: {filed}):\n" + "\n".join(self.failures)
        )


async def _emit_filed(emit, run_id: str, link: IssueLink, warning: str | None) -> None:
    data = {"phase": "file", "issue": link.model_dump(mode="json")}
    if warning:
        await emit(
            run_id,
            "issue.label_warning",
            f"{link.title}: {warning}",
            {**data, "warning": warning},
        )
    await emit(run_id, "issue.created", f"Filed: {link.title}", data)


class _PlanNodes:
    """The plan graph's nodes and routing, over one set of dependencies."""

    def __init__(self, deps: PlanGraphDeps):
        self.deps = deps
        self.settings = deps.settings
        self.store = deps.store

    async def emit(
        self, run_id: str, type: str, message: str | None = None, data: dict | None = None
    ):
        return await self.deps.recorder.emit(run_id, type, message=message, data=data or {})

    async def prepare(self, state: RunState) -> RunState:
        provider = get_repo_provider(self.settings, state.get("repo"))
        workspace, base_sha = await prepare_workspace(self.settings, self.emit, state, provider)
        updates: RunState = {"workspace": str(workspace), "base_sha": base_sha}
        return await finish_prepare(self.store, self.emit, state["run_id"], updates, provider)

    async def interview(self, state: RunState) -> RunState:
        """One interview round: a question, or the plan proposal."""
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Refining idea", {"phase": "interview"})
        result = await self.deps.planner.send(
            request=AgentSend(
                task=state["task"],
                answer=state.get("answer"),
                review_feedback=state.get("plan_feedback"),
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
            emit=functools.partial(self.emit, run_id),
        )
        if isinstance(result, AgentFailure):
            return failed_round(result)
        if isinstance(result, AgentQuestion):
            await self._waiting(run_id, "interview")
            return {
                # The answer and feedback were consumed by this round; the
                # session keeps every earlier question and answer in context.
                "answer": None,
                "plan_feedback": None,
                "question": result.question,
                # Who asked: the resume routes the answer back into the
                # asking role's session.
                "question_agent": str(AgentRole.PLANNER),
                "plan_proposal": None,
                "blocked": None,
            }

        return await self._proposed(run_id, result)

    async def _waiting(self, run_id: str, phase: str) -> None:
        await self.emit(
            run_id,
            "phase.finished",
            "Waiting for your answer",
            {"phase": phase, "status": "question"},
        )

    async def _proposed(self, run_id: str, result: AgentDone) -> RunState:
        proposal = _proposal_of(result)
        await self.emit(
            run_id,
            "phase.finished",
            f"Plan proposed ({len(proposal.items)} issue(s))",
            {"phase": "interview", "status": "done", "issues": len(proposal.items)},
        )
        return {
            "blocked": None,
            "answer": None,
            "plan_feedback": None,
            "question": None,
            "question_agent": None,
            "plan_proposal": proposal,
            "review_approved": False,
            # The goal title names the plan; it is the run's summary line.
            "summary": result.payload.summary or proposal.goal_title,
        }

    async def review(self, state: RunState) -> RunState:
        """One plan review round: the binary verdict on the proposal."""
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Plan review", {"phase": "plan_reviewer"})
        result, breach = await send_validated_round(
            self.deps.plan_reviewer,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=AgentSend(
                task=state["task"],
                answer=state.get("answer"),
                proposal=state.get("plan_proposal"),
                interview=state.get("interview_log") or [],
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
        )
        if isinstance(result, AgentFailure):
            return failed_round(result)
        cleared: RunState = {
            "blocked": None,
            "answer": None,
            "question": None,
            "question_agent": None,
        }
        if breach is not None:
            return {
                **cleared,
                "protocol_breach": ProtocolBreach(
                    role=str(AgentRole.PLAN_REVIEWER), detail=breach
                ),
            }
        if isinstance(result, AgentQuestion):
            await self._waiting(run_id, "plan_reviewer")
            return {
                **cleared,
                "question": result.question,
                "question_agent": str(AgentRole.PLAN_REVIEWER),
            }

        assert isinstance(result, AgentDone)
        return {**cleared, **await self._verdict(state, result)}

    async def _verdict(self, state: RunState, result: AgentDone) -> RunState:
        run_id = state["run_id"]
        done = validated_decision(result)
        if done.approved:
            await self.emit(
                run_id,
                "phase.finished",
                "Plan approved",
                {"phase": "plan_reviewer", "approved": True},
            )
            return {"review_approved": True}

        assert isinstance(done.feedback, PlanReviewFeedback)
        await self.emit(
            run_id,
            "phase.finished",
            "Plan rejected",
            {
                "phase": "plan_reviewer",
                "approved": False,
                "feedback": done.feedback.model_dump(),
            },
        )
        return {
            "review_approved": False,
            "plan_feedback": done.feedback.planner,
            "plan_proposal": None,
            "plan_rejections": (state.get("plan_rejections") or 0) + 1,
        }

    async def ask(self, state: RunState) -> RunState:
        """Relay one agent's question to the human."""
        question = state.get("question")
        if not question:
            return {"answer": None}
        run_id = state["run_id"]
        asker = str(state.get("question_agent") or AgentRole.PLANNER)
        await self.emit(run_id, "phase.started", "Interview question", {"phase": "clarify"})
        if blocked := state.get("blocked"):
            remark = await wait_until_unblocked(self.store, state, blocked)
            return {"question": None, **_heard(state, remark)}
        answer = interrupt(
            {
                "kind": "agent_question",
                "title": f"The {asker.replace('_', ' ')} has a question",
                "question": question,
            }
        )
        await self.emit(run_id, "phase.finished", "Answered", {"phase": "clarify"})
        return {
            "answer": str(answer),
            "interview_log": _logged(state, f"Question: {question}\nAnswer: {answer}"),
        }

    async def escalation(self, state: RunState) -> RunState:
        """The plan reviewer's verdict stayed unusable, or its rejections
        reached the bound: the human decides."""
        run_id = state["run_id"]
        breach = state.get("protocol_breach")
        origin, title, question, cancel_detail = _escalation_case(state)
        await self.emit(
            run_id,
            "phase.started",
            "Waiting for a decision",
            {"phase": "escalation", "origin": str(origin)},
        )
        answer = interrupt(
            {
                "kind": "escalation",
                "origin": str(origin),
                "title": title,
                "question": question,
                "choices": list(GATE_CHOICES),
                "destructive": list(GATE_DESTRUCTIVE),
                "prompt": True,
            }
        )
        choice, remark = choice_and_remark(answer)
        if choice == GATE_CANCEL:
            raise RunCancelled(
                f"cancelled by user at the {origin} escalation: {cancel_detail}"
            )
        await self.emit(
            run_id,
            "phase.finished",
            "Continuing",
            {"phase": "escalation", "decision": choice, "origin": str(origin)},
        )
        if breach is not None:
            return {
                "protocol_breach": None,
                "escalation_return": "plan_reviewer",
                **_heard(state, remark),
            }
        # Continue buys a full cycle; the feedback stays for the planner.
        return {
            "plan_rejections": 0,
            "escalation_return": "interview",
            **_heard(state, remark),
        }

    async def confirm(self, state: RunState) -> RunState:
        """Both sides agree there is nothing more to refine — or not yet."""
        proposal = state.get("plan_proposal")
        if proposal is None:
            return {}
        run_id = state["run_id"]
        await self.emit(
            run_id,
            "phase.started",
            "Waiting for your confirmation",
            {"phase": "confirm"},
        )
        answer = interrupt(
            {
                "kind": "plan_confirm",
                "title": "Confirm the issue plan",
                "question": _plan_question(proposal, state.get("repo")),
                "goal": proposal.goal_title,
                "repo": state.get("repo"),
                # Each issue exactly as it would be filed, for the cockpit.
                "issues": [
                    {"title": item.title.strip(), "body": issue_body(proposal, step, item)}
                    for step, item in enumerate(proposal.items, start=1)
                ],
                "choices": list(PLAN_CHOICES),
                "destructive": list(PLAN_DESTRUCTIVE),
            }
        )
        choice, remark = choice_and_remark(answer)
        files = choice == PLAN_FILE
        await self.emit(
            run_id,
            "phase.finished",
            "Confirmed" if files else "Refining further",
            {"phase": "confirm", "decision": choice},
        )
        updates: RunState = {"plan_decision": choice, "plan_remark": remark if files else None}
        if remark and not files:
            updates |= self._feedback(state, remark)
        return updates

    @staticmethod
    def _feedback(state: RunState, feedback: str) -> RunState:
        """What should change about the plan, for the planner and its reviewer."""
        return {
            "answer": f"{_FEEDBACK}{feedback}",
            "interview_log": _logged(state, f"Feedback on a proposed plan: {feedback}"),
        }

    async def revise(self, state: RunState) -> RunState:
        """The human wants changes: collect the feedback, re-enter the interview."""
        run_id = state["run_id"]
        await self.emit(
            run_id, "phase.started", "Waiting for revision feedback", {"phase": "clarify"}
        )
        feedback = interrupt(
            {
                "kind": "agent_question",
                "title": "What should change about the plan?",
                "question": (
                    "What should change about the proposed plan? Your answer "
                    "goes back to the planner; answer \"nothing\" to file it "
                    "as proposed."
                ),
            }
        )
        await self.emit(run_id, "phase.finished", "Revision received", {"phase": "clarify"})
        return self._feedback(state, str(feedback))

    async def file(self, state: RunState) -> RunState:
        """File the confirmed plan on the work tracker, once: one issue per
        item, all carrying the goal title as their grouping label."""
        run_id = state["run_id"]
        proposal = state.get("plan_proposal")
        items = proposal.items if proposal is not None else []
        label = (proposal.goal_title.strip() if proposal is not None else "") or None
        await self.emit(
            run_id,
            "phase.started",
            f"Filing {len(items)} issue(s)",
            {"phase": "file"},
        )
        filing = _Filing(get_issue_tracker(self.settings), state, label)
        for step, item in enumerate(items, start=1):
            if link := await filing.file(step, item):
                await _emit_filed(self.emit, run_id, link, filing.warning)
        links = filing.links
        # Persist what was filed even if a later issue failed: the human must
        # be able to see exactly which issues exist now.
        await self.store.update_run(run_id, issue_links=links)
        filing.check(len(items))
        await self.emit(
            run_id,
            "phase.finished",
            f"Filed {len(links)} issue(s)",
            {"phase": "file", "issues": [link.model_dump(mode="json") for link in links]},
        )
        summary = state.get("summary") or "Issues filed"
        return {
            "issue_links": links,
            "summary": f"{summary} — {len(links)} issue(s) filed",
        }

    async def done(self, state: RunState) -> RunState:
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        await self.deps.planner.close_run(run_id)
        await self.deps.plan_reviewer.close_run(run_id)
        await self.emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    @staticmethod
    def after_interview(state: RunState) -> str:
        return "ask" if state.get("question") else "plan_reviewer"

    def after_review(self, state: RunState) -> str:
        if state.get("question"):
            return "ask"
        if state.get("protocol_breach"):
            return "escalation"
        if state.get("review_approved"):
            return "confirm"
        if (state.get("plan_rejections") or 0) >= self.settings.attempts:
            return "escalation"
        return "interview"

    @staticmethod
    def after_escalation(state: RunState) -> str:
        return state.get("escalation_return") or "interview"

    @staticmethod
    def after_ask(state: RunState) -> str:
        """The answer returns to the asking role's session."""
        if state.get("question_agent") == AgentRole.PLAN_REVIEWER:
            return "plan_reviewer"
        return "interview"

    @staticmethod
    def after_confirm(state: RunState) -> str:
        decision = str(state.get("plan_decision") or "")
        # An unrecognized value (tampered or legacy state only) falls through
        # to the non-destructive branch: nothing is filed, the human is asked
        # what to change instead.
        if decision == PLAN_FILE:
            return "file"
        # A remark beside "Keep refining" already says what should change.
        return "interview" if state.get("answer") else "revise"


def build_plan_graph(deps: PlanGraphDeps, checkpointer):
    nodes = _PlanNodes(deps)
    graph = StateGraph(RunState)
    # Every node checks cancellation on entry; there is no guard phase.
    for name, node in (
        ("prepare", nodes.prepare),
        ("interview", nodes.interview),
        ("plan_reviewer", nodes.review),
        ("ask", nodes.ask),
        ("escalation", nodes.escalation),
        ("confirm", nodes.confirm),
        ("revise", nodes.revise),
        ("file", nodes.file),
        ("done", nodes.done),
    ):
        graph.add_node(name, guarded(deps.store, name, node))
    _add_plan_edges(graph, nodes)
    return graph.compile(checkpointer=checkpointer)


def _add_plan_edges(graph: StateGraph, nodes: _PlanNodes) -> None:
    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "interview")
    graph.add_conditional_edges(
        "interview",
        nodes.after_interview,
        {"ask": "ask", "plan_reviewer": "plan_reviewer"},
    )
    graph.add_conditional_edges(
        "plan_reviewer",
        nodes.after_review,
        {
            "ask": "ask",
            "escalation": "escalation",
            "confirm": "confirm",
            "interview": "interview",
        },
    )
    graph.add_conditional_edges(
        "ask",
        nodes.after_ask,
        {"interview": "interview", "plan_reviewer": "plan_reviewer"},
    )
    graph.add_conditional_edges(
        "escalation",
        nodes.after_escalation,
        {"interview": "interview", "plan_reviewer": "plan_reviewer"},
    )
    graph.add_conditional_edges(
        "confirm",
        nodes.after_confirm,
        {"revise": "revise", "interview": "interview", "file": "file"},
    )
    # The revision feedback goes back into the same planner session.
    graph.add_edge("revise", "interview")
    graph.add_edge("file", "done")
    graph.add_edge("done", END)
