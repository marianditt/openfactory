"""The plan workflow graph: an interview that ends in filed issues.

    prepare → interview → plan_reviewer → confirm → (revise | file) → done
                  ⇅              ⇅
                 ask            ask

The planner agent interviews the human — one question per round — until it can
state the problem; then it hands in a plan: a goal, a brief numbered
outline, and one task per step. The read-only plan reviewer judges every
plan against the readiness criteria. A rejection returns to
the planner's session, which interviews again; only an approved plan
reaches the `confirm` decision, where the human agrees that *both* sides are
done refining before anything leaves the factory. Choosing to refine more asks
what should change (free text) and re-enters the interview. An agent that
hands in nothing valid with its second attempt either, or rejections reaching
the `attempts` bound, park the run on the human (`escalation`).

Everything with side effects happens after its interrupt: filing runs
strictly once the human confirmed, so a resume never files an issue twice.
Each task becomes one tracker issue with the fixed body of
`openfactory.plan_issues` and a tracker-safe label derived from the plan's goal
as the grouping label.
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
    AgentFailure,
    AgentRunner,
    AgentSend,
)
from ..config import Settings
from ..connectors.issues import IssueTrackerError, get_issue_tracker
from ..connectors.repos import get_repo_provider
from ..events import EventRecorder
from ..messages import Message, Plan, Question, Result, as_text, remarks_by_receiver
from ..models import (
    GATE_CANCEL,
    GATE_CHOICES,
    GATE_DESTRUCTIVE,
    AgentRole,
    EscalationOrigin,
    IssueLink,
)
from ..plan_issues import issue_body
from ..store import Store
from .graph import wait_until_unblocked
from .nodes import (
    RunCancelled,
    choice_and_remark,
    failed_round,
    finish_prepare,
    guarded,
    joined_remarks,
    prepare_workspace,
    send_round,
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

# How much of each issue's scope the confirm question carries.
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


def _plan_question(plan: Plan, repo: str | None) -> str:
    """Render the proposed plan for the confirm decision (plain text)."""
    lines = [
        f"Goal: {plan.goal}",
        "",
        "Plan:",
        *plan.outline,
        "",
        f"{len(plan.tasks)} issue(s), one per plan step:",
    ]
    for index, task in enumerate(plan.tasks, start=1):
        lines.append(f"{index}. {task.goal}")
        if task.context:
            lines.append("   " + "\n".join(task.context)[:_BODY_IN_QUESTION])
    where = repo or "the default repository"
    lines.append("")
    lines.append(f"File them on {where}?")
    return "\n".join(lines)


def _escalation_case(state: RunState, verdict: str) -> tuple[EscalationOrigin, str, str, str]:
    """What the human decides about: origin, title, question, and, should
    they cancel, why the run ended. `verdict` is the plan reviewer's rejection."""
    breach = state.get("protocol_breach")
    if breach is not None:
        role = AgentRole(breach.role).label
        detail = breach.detail[:_DETAIL_IN_QUESTION]
        return (
            EscalationOrigin.PROTOCOL_BREACH,
            f"The {role} handed in nothing valid",
            f"The {role} handed in nothing valid, not even when it was asked "
            "again. Nothing was guessed. Continue with "
            f"the {role}, or cancel the run?\n\n{detail}",
            f"the {role} handed in nothing valid:\n{detail}",
        )
    rejections = state.get("plan_rejections") or 0
    detail = verdict[:_DETAIL_IN_QUESTION]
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

    def __init__(self, tracker, state: RunState, plan: Plan) -> None:
        self.tracker = tracker
        self.repo = state.get("repo")
        self.plan = plan
        self.remark = state.get("plan_remark")
        self.label = plan.goal
        self.links: list[IssueLink] = []
        self.failures: list[str] = []
        # The label warning of the issue filed last.
        self.warning: str | None = None

    async def file(self, index: int) -> IssueLink | None:
        title = self.plan.tasks[index].goal
        try:
            created = await self.tracker.create_issue(
                self.repo,
                title=title,
                body=issue_body(self.plan, index, self.remark),
                label=self.label,
            )
        except IssueTrackerError as exc:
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
        raise RuntimeError(
            f"the issue tracker rejected {len(self.failures)} of {total} "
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
        """One interview round: a question, or the plan."""
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Refining idea", {"phase": "interview"})
        result = await send_round(
            self.deps.planner,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=AgentSend(
                task=state["task"],
                received=self._received(state, "plan_review"),
                answer=state.get("answer"),
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
        )
        if isinstance(result, AgentFailure):
            return {"blocked": None, **failed_round(result)}
        file = self.store.steps.put(run_id, result)
        # The answer and the verdict were consumed by this round; the
        # session keeps every earlier question and answer in context.
        spent: RunState = {"blocked": None, "answer": None, "plan_review": None}
        if isinstance(result, Question):
            return {**spent, "plan": None, **await self._waiting(run_id, "interview", result)}
        assert isinstance(result, Plan)
        await self.emit(
            run_id,
            "phase.finished",
            f"Plan proposed ({len(result.tasks)} issue(s))",
            {"phase": "interview", "status": "done", "issues": len(result.tasks)},
        )
        return {
            **spent,
            "question": None,
            "question_agent": None,
            "plan": file,
            "review_approved": False,
            # The goal names the plan; it is the run's summary line.
            "summary": result.goal,
        }

    def _message(self, state: RunState, key: str) -> Message | None:
        file = state.get(key)
        return self.store.steps.message(state["run_id"], file) if file else None

    def _received(self, state: RunState, key: str) -> dict[str, Message]:
        message = self._message(state, key)
        return {str(state.get(key)): message} if message else {}

    def _plan(self, state: RunState) -> Plan | None:
        plan = self._message(state, "plan")
        return plan if isinstance(plan, Plan) else None

    async def _waiting(self, run_id: str, phase: str, question: Question) -> RunState:
        await self.emit(
            run_id,
            "phase.finished",
            "Waiting for your answer",
            {"phase": phase, "status": "question"},
        )
        # Who asked: the answer goes back into that role's session.
        return {"question": as_text(question), "question_agent": question.from_}

    async def review(self, state: RunState) -> RunState:
        """One plan review round: the binary verdict on the plan."""
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Plan review", {"phase": "plan_reviewer"})
        result = await send_round(
            self.deps.plan_reviewer,
            functools.partial(self.emit, run_id),
            steps=self.store.steps,
            request=AgentSend(
                task=state["task"],
                received=self._received(state, "plan"),
                answer=state.get("answer"),
                interview=state.get("interview_log") or [],
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
        )
        spent: RunState = {
            "blocked": None,
            "answer": None,
            "question": None,
            "question_agent": None,
        }
        if isinstance(result, AgentFailure):
            updates = failed_round(result)
            return updates if updates.get("blocked") else {**spent, **updates}
        file = self.store.steps.put(run_id, result)
        if isinstance(result, Question):
            return {**spent, **await self._waiting(run_id, "plan_reviewer", result)}
        assert isinstance(result, Result)
        return {**spent, **await self._verdict(state, result, file)}

    async def _verdict(self, state: RunState, verdict: Result, file: str) -> RunState:
        run_id = state["run_id"]
        if verdict.status == "ok":
            await self.emit(
                run_id,
                "phase.finished",
                "Plan approved",
                {"phase": "plan_reviewer", "approved": True, "summary": as_text(verdict)},
            )
            return {"review_approved": True}
        await self.emit(
            run_id,
            "phase.finished",
            "Plan rejected",
            {
                "phase": "plan_reviewer",
                "approved": False,
                "summary": "\n".join(verdict.summary),
                "feedback": remarks_by_receiver(verdict),
            },
        )
        return {
            "review_approved": False,
            "plan_review": file,
            "plan": None,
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
        verdict = self._message(state, "plan_review")
        origin, title, question, cancel_detail = _escalation_case(
            state, as_text(verdict) if verdict else ""
        )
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
                "escalation_return": (
                    "plan_reviewer" if breach.role == AgentRole.PLAN_REVIEWER else "interview"
                ),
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
        plan = self._plan(state)
        if plan is None:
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
                "question": _plan_question(plan, state.get("repo")),
                "goal": plan.goal,
                "repo": state.get("repo"),
                # Each issue exactly as it would be filed, for the cockpit.
                "issues": [
                    {"title": task.goal, "body": issue_body(plan, index)}
                    for index, task in enumerate(plan.tasks)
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
        task, all carrying the goal as their grouping label."""
        run_id = state["run_id"]
        plan = self._plan(state)
        if plan is None:
            raise RuntimeError("there is no plan to file")
        await self.emit(
            run_id,
            "phase.started",
            f"Filing {len(plan.tasks)} issue(s)",
            {"phase": "file"},
        )
        filing = _Filing(get_issue_tracker(self.settings), state, plan)
        for index in range(len(plan.tasks)):
            if link := await filing.file(index):
                await _emit_filed(self.emit, run_id, link, filing.warning)
        links = filing.links
        # Persist what was filed even if a later issue failed: the human must
        # be able to see exactly which issues exist now.
        await self.store.update_run(run_id, issue_links=links)
        filing.check(len(plan.tasks))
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
        if state.get("protocol_breach"):
            return "escalation"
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
        {"ask": "ask", "escalation": "escalation", "plan_reviewer": "plan_reviewer"},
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
