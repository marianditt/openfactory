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

from ..agents.base import (
    AgentFailure,
    AgentRunner,
    AgentSend,
)
from ..config import Settings
from ..connectors.issues import IssueTrackerError, get_issue_tracker
from ..connectors.repos import get_repo_provider
from ..events import EventRecorder
from ..factory_results import factory_result, reference
from ..mentions import open_mentions
from ..messages import (
    Answer,
    Message,
    Plan,
    Question,
    Result,
    as_text,
    human_task,
    remarks_by_receiver,
)
from ..models import (
    GATE_CANCEL,
    GATE_CONTINUE,
    PLAN_AGENTS,
    AgentRole,
    EscalationOrigin,
    IssueLink,
)
from ..plan_issues import issue_body
from ..steps import ORDER
from ..store import Store
from .escalation import EscalationCase, broken_rule_case, escalation_payload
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

# Choices offered by the `confirm` decision. The human answers with one of
# these exact strings — the cockpit renders them as buttons and the respond
# API refuses anything else. Nothing here is destructive: filing creates
# issues, and refusing to file destroys nothing.
PLAN_FILE = "File the issues"
PLAN_REVISE = "Keep refining"
PLAN_CHOICES = [PLAN_FILE, PLAN_REVISE]
PLAN_DESTRUCTIVE: list[str] = []
_PLAN_EFFECTS = {
    PLAN_FILE: "Each task becomes an issue.",
    PLAN_REVISE: "The planner works on the plan again, with what you add.",
}


@dataclass
class PlanGraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    planner: AgentRunner
    # The read-only judge of every proposal before the human sees it.
    plan_reviewer: AgentRunner


def _described(plan: Plan) -> str:
    """The proposed plan for the confirm decision, as plain text."""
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
            lines.append("   " + "\n".join(task.context))
    return "\n".join(lines)


def _rejections_case(state: RunState, verdict: Result | None) -> EscalationCase:
    """The plan reviewer's rejections, the last of which is `verdict`, reached the bound."""
    rejections = state.get("plan_rejections") or 0
    detail = as_text(verdict) if verdict else ""
    return EscalationCase(
        origin=EscalationOrigin.PLAN_REVIEWER,
        title="The plan reviewer keeps rejecting",
        question="Continue with the planner, or cancel the run?",
        reason=f"The plan reviewer rejected the plan {rejections} time(s).\n\n{detail}",
        cancel_detail=f"the plan reviewer rejected the plan {rejections} time(s)",
        choices={
            GATE_CONTINUE: "The planner goes on with all attempts available again.",
            GATE_CANCEL: "The run ends.",
        },
    )


class _Filing:
    """The issues of one confirmed plan, as they get filed."""

    def __init__(self, tracker, state: RunState, plan: Plan, remark: str) -> None:
        self.tracker = tracker
        self.repo = state.get("repo")
        self.plan = plan
        self.remark = remark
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


async def _announce_filed(
    recorder: EventRecorder, run_id: str, link: IssueLink, warning: str | None
) -> None:
    await recorder.note(run_id, "action", f"Filed: {link.title}")
    if warning:
        await recorder.note(run_id, "error", f"{link.title}: {warning}")
    data = {"phase": "file", "issue": link.model_dump(mode="json")}
    await recorder.emit(run_id, "issue.created", message=f"Filed: {link.title}", data=data)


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
        self.store.steps.order(state["run_id"], human_task(state["task"]))
        return await finish_prepare(self.store, self.emit, state, updates, provider)

    async def interview(self, state: RunState) -> RunState:
        """One interview round: a question, or the plan."""
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Refining idea", {"phase": "interview"})
        result = await send_round(
            self.deps.planner,
            functools.partial(self.deps.recorder.note, run_id),
            steps=self.store.steps,
            request=AgentSend(
                received=self._received(
                    state,
                    state.get("plan_review"),
                    *self.store.steps.with_questions(
                        run_id, [*(state.get("answers") or []), *self._unheard(run_id)]
                    ),
                ),
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
        )
        if isinstance(result, AgentFailure):
            return {"blocked": None, **failed_round(self.store.steps, state, result)}
        file = self.store.steps.put(run_id, result)
        # The answer and the verdict were consumed by this round; the
        # session keeps every earlier question and answer in context.
        spent: RunState = {"blocked": None, "answers": [], "plan_review": None}
        if isinstance(result, Question):
            return {**spent, "plan": None, **await self._waiting(run_id, "interview", result, file)}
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

    def _unheard(self, run_id: str) -> list[str]:
        """What the human said to the planner and it does not know yet."""
        return open_mentions(self.store.steps, run_id, AgentRole.PLANNER)

    def _message(self, state: RunState, key: str) -> Message | None:
        file = state.get(key)
        return self.store.steps.message(state["run_id"], file) if file else None

    def _received(self, state: RunState, *files: str | None) -> dict[str, Message]:
        """What an agent works on: the human's idea, and the messages in `files`."""
        return received(self.store.steps, state["run_id"], ORDER, *files)

    def _plan(self, state: RunState) -> Plan:
        """The proposed plan, which the step is about."""
        plan = self._message(state, "plan")
        assert isinstance(plan, Plan)
        self.store.steps.receive(state["run_id"], [str(state["plan"])])
        return plan

    async def _waiting(
        self, run_id: str, phase: str, question: Question, file: str
    ) -> RunState:
        await self.emit(
            run_id,
            "phase.finished",
            "Waiting for your answer",
            {"phase": phase, "status": "question"},
        )
        # Who asked: the answer goes back into that role's session.
        return {"question": file, "question_agent": question.from_}

    async def review(self, state: RunState) -> RunState:
        """One plan review round: the binary verdict on the plan."""
        run_id = state["run_id"]
        await self.emit(run_id, "phase.started", "Plan review", {"phase": "plan_reviewer"})
        steps = self.store.steps
        said = steps.with_questions(run_id, steps.answers(run_id))
        result = await send_round(
            self.deps.plan_reviewer,
            functools.partial(self.deps.recorder.note, run_id),
            steps=steps,
            request=AgentSend(
                received=self._received(state, state.get("plan"), *said),
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
        )
        spent: RunState = {
            "blocked": None,
            "answers": [],
            "question": None,
            "question_agent": None,
        }
        if isinstance(result, AgentFailure):
            updates = failed_round(self.store.steps, state, result)
            return updates if updates.get("blocked") else {**spent, **updates}
        file = self.store.steps.put(run_id, result)
        if isinstance(result, Question):
            return {**spent, **await self._waiting(run_id, "plan_reviewer", result, file)}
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
        run_id, steps = state["run_id"], self.store.steps
        await self.emit(run_id, "phase.started", "Interview question", {"phase": "clarify"})
        if blocked := state.get("blocked"):
            return await wait_until_unblocked(self.store, state, blocked)
        question = self._message(state, "question")
        assert isinstance(question, Question)
        steps.receive(run_id, [str(state["question"])])
        file, answer = hear(
            steps,
            run_id,
            question,
            {
                "kind": "agent_question",
                "agents": PLAN_AGENTS,
                "title": f"The {AgentRole(question.from_).label} has a question",
                "question": as_text(question),
            },
        )
        await self.emit(run_id, "phase.finished", "Answered", {"phase": "clarify"})
        return heard(state, file, answer)

    async def escalation(self, state: RunState) -> RunState:
        """The plan reviewer's verdict stayed unusable, or its rejections
        reached the bound: the human decides."""
        run_id = state["run_id"]
        broken = state.get("broken_rule")
        about = broken.result if broken else state.get("plan_review")
        found = self.store.steps.message(run_id, about) if about else None
        case = broken_rule_case(broken, found) if broken else _rejections_case(state, found)
        self.store.steps.receive(run_id, [about] if about else [])
        payload = {**escalation_payload(case), "agents": PLAN_AGENTS}
        file, answer = await decide(self.store, self.emit, run_id, case, payload)
        if broken:
            return {
                "broken_rule": None,
                "escalation_return": broken.back_to,
                **heard(state, file, answer),
            }
        # Continue buys a full cycle; the feedback stays for the planner.
        return {
            "plan_rejections": 0,
            "escalation_return": "interview",
            **heard(state, file, answer),
        }

    async def confirm(self, state: RunState) -> RunState:
        """Both sides agree there is nothing more to refine — or not yet."""
        run_id, plan = state["run_id"], self._plan(state)
        await self.emit(
            run_id,
            "phase.started",
            "Waiting for your confirmation",
            {"phase": "confirm"},
        )
        file, answer = ask(
            self.store.steps,
            run_id,
            Asking(
                topic="plan",
                question=f"File these issues on {state.get('repo') or 'the default repository'}?",
                reason=_described(plan),
                choices=_PLAN_EFFECTS,
                payload={
                    "kind": "plan_confirm",
                    # Only when it is refined; filing ends their work.
                    "agents": PLAN_AGENTS,
                    "title": "Confirm the issue plan",
                    "goal": plan.goal,
                    "repo": state.get("repo"),
                    # Each issue exactly as it would be filed, for the cockpit.
                    "issues": [
                        {"title": task.goal, "body": issue_body(plan, index)}
                        for index, task in enumerate(plan.tasks)
                    ],
                    "destructive": list(PLAN_DESTRUCTIVE),
                },
            ),
        )
        files = answer.choice == PLAN_FILE
        await self.emit(
            run_id,
            "phase.finished",
            "Confirmed" if files else "Refining further",
            {"phase": "confirm", "decision": answer.choice},
        )
        updates: RunState = {"plan_decision": answer.choice}
        return {**updates, "plan_answer": file} if files else {**updates, **heard(state, file, answer)}

    async def revise(self, state: RunState) -> RunState:
        """The human wants changes: collect the feedback, re-enter the interview."""
        run_id = state["run_id"]
        await self.emit(
            run_id, "phase.started", "Waiting for revision feedback", {"phase": "clarify"}
        )
        file, answer = ask(
            self.store.steps,
            run_id,
            Asking(
                topic="plan",
                question="What should change about the proposed plan?",
                reason=(
                    "Your answer goes back to the planner; answer \"nothing\" to file it "
                    "as proposed."
                ),
                payload={
                    "kind": "agent_question",
                    "title": "What should change about the plan?",
                    "agents": PLAN_AGENTS,
                },
            ),
        )
        await self.emit(run_id, "phase.finished", "Revision received", {"phase": "clarify"})
        return heard(state, file, answer)

    async def file(self, state: RunState) -> RunState:
        """File the confirmed plan on the work tracker, once: one issue per
        task, all carrying the goal as their grouping label."""
        run_id = state["run_id"]
        plan = self._plan(state)
        await self.emit(
            run_id,
            "phase.started",
            f"Filing {len(plan.tasks)} issue(s)",
            {"phase": "file"},
        )
        answer = self._message(state, "plan_answer")
        self.store.steps.receive(run_id, [str(state["plan"]), str(state["plan_answer"])])
        remark = "\n".join(answer.text) if isinstance(answer, Answer) else ""
        filing = _Filing(get_issue_tracker(self.settings), state, plan, remark)
        for index in range(len(plan.tasks)):
            if link := await filing.file(index):
                await _announce_filed(self.deps.recorder, run_id, link, filing.warning)
        links = filing.links
        # Persist what was filed even if a later issue failed: the human must
        # be able to see exactly which issues exist now.
        await self.store.update_run(run_id, issue_links=links)
        filing.check(len(plan.tasks))
        issues = [ref for link in links for ref in reference("issue", link.number or link.url, url=link.url)]
        step = self.store.steps.number(run_id)
        filed = factory_result(step, "ok", f"Filed {len(links)} issue(s)", references=issues)
        self.store.steps.put(run_id, filed)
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
        steps, summary = self.store.steps, state.get("summary") or "The run is finished"
        steps.put(run_id, factory_result(steps.number(run_id), "ok", summary))
        await self.emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    @staticmethod
    def after_interview(state: RunState) -> str:
        if state.get("broken_rule"):
            return "escalation"
        return "ask" if waits(state) else "plan_reviewer"

    def after_review(self, state: RunState) -> str:
        if waits(state):
            return "ask"
        if state.get("broken_rule"):
            return "escalation"
        if state.get("review_approved"):
            return "interview" if self._unheard(state["run_id"]) else "confirm"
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
        return "interview" if state.get("answers") else "revise"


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
