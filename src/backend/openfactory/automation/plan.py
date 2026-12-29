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
    RunCancelled,
    failed_round,
    send_validated_round,
    validated_decision,
    wait_until_unblocked,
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


def build_plan_graph(deps: PlanGraphDeps, checkpointer):
    settings = deps.settings
    store = deps.store
    recorder = deps.recorder
    planner = deps.planner
    plan_reviewer = deps.plan_reviewer

    async def emit(run_id: str, type: str, message: str | None = None, data: dict | None = None):
        return await recorder.emit(run_id, type, message=message, data=data or {})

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
        provider = get_repo_provider(settings, state.get("repo"))
        base_sha = await provider.prepare(workspace, state.get("repo"))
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
        }

    async def interview(state: RunState) -> RunState:
        """One interview round: a question, or the plan proposal."""
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Refining idea", {"phase": "interview"})

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        result = await planner.send(
            request=AgentSend(
                task=state["task"],
                answer=state.get("answer"),
                review_feedback=state.get("plan_feedback"),
                workspace=Path(state["workspace"]),
                run_id=run_id,
            ),
            emit=agent_emit,
        )
        if isinstance(result, AgentFailure):
            return failed_round(result)
        if isinstance(result, AgentQuestion):
            await emit(
                run_id,
                "phase.finished",
                "Waiting for your answer",
                {"phase": "interview", "status": "question"},
            )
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

        proposal = _proposal_of(result)
        await emit(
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

    async def review(state: RunState) -> RunState:
        """One plan review round: the binary verdict on the proposal."""
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Plan review", {"phase": "plan_reviewer"})

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        result, breach = await send_validated_round(
            plan_reviewer,
            agent_emit,
            phase="plan_reviewer",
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
            await emit(
                run_id,
                "phase.finished",
                "Waiting for your answer",
                {"phase": "plan_reviewer", "status": "question"},
            )
            return {
                **cleared,
                "question": result.question,
                "question_agent": str(AgentRole.PLAN_REVIEWER),
            }

        assert isinstance(result, AgentDone)
        done = validated_decision(result)
        if done.approved:
            await emit(
                run_id,
                "phase.finished",
                "Plan approved",
                {"phase": "plan_reviewer", "approved": True},
            )
            return {**cleared, "review_approved": True}

        assert isinstance(done.feedback, PlanReviewFeedback)
        await emit(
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
            **cleared,
            "review_approved": False,
            "plan_feedback": done.feedback.planner,
            "plan_proposal": None,
            "plan_rejections": (state.get("plan_rejections") or 0) + 1,
        }

    async def ask(state: RunState) -> RunState:
        """Relay one agent's question to the human."""
        question = state.get("question")
        if not question:
            return {"answer": None}
        run_id = state["run_id"]
        asker = str(state.get("question_agent") or AgentRole.PLANNER)
        await emit(run_id, "phase.started", "Interview question", {"phase": "clarify"})
        if blocked := state.get("blocked"):
            return await wait_until_unblocked(store, run_id, asker, question, blocked)
        answer = interrupt(
            {
                "kind": "agent_question",
                "title": f"The {asker.replace('_', ' ')} has a question",
                "question": question,
            }
        )
        await emit(run_id, "phase.finished", "Answered", {"phase": "clarify"})
        return {
            "answer": str(answer),
            "interview_log": [
                *(state.get("interview_log") or []),
                f"Question: {question}\nAnswer: {answer}",
            ],
        }

    async def escalation(state: RunState) -> RunState:
        """The plan reviewer's verdict stayed unusable, or its rejections
        reached the bound: the human decides."""
        run_id = state["run_id"]
        breach = state.get("protocol_breach")
        if breach is not None:
            role = AgentRole(breach.role).label
            origin = EscalationOrigin.PROTOCOL_BREACH
            detail = breach.detail[:_DETAIL_IN_QUESTION]
            title = f"The {role} could not make a valid decision"
            question = (
                f"The {role} returned an unusable result even after one "
                "correction round. No decision was guessed. Continue with "
                f"the {role}, or cancel the run?\n\n{detail}"
            )
            cancel_detail = f"the {role} could not satisfy the result protocol:\n{detail}"
        else:
            rejections = state.get("plan_rejections") or 0
            origin = EscalationOrigin.PLAN_REVIEWER
            detail = (state.get("plan_feedback") or "")[:_DETAIL_IN_QUESTION]
            title = "The plan reviewer keeps rejecting"
            question = (
                f"The plan reviewer rejected the plan {rejections} time(s). "
                f"Continue with the planner, or cancel the run?\n\n{detail}"
            )
            cancel_detail = (
                f"the plan reviewer rejected the plan {rejections} time(s):\n{detail}"
            )
        await emit(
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
        # A note beside the choice arrives as a dict; see the graph runner.
        note = None
        if isinstance(answer, dict):
            note = str(answer.get("prompt") or "").strip() or None
            answer = answer.get("choice")
        if str(answer) == GATE_CANCEL:
            raise RunCancelled(
                f"cancelled by user at the {origin} escalation: {cancel_detail}"
            )
        await emit(
            run_id,
            "phase.finished",
            "Continuing",
            {"phase": "escalation", "decision": str(answer), "origin": str(origin)},
        )
        if breach is not None:
            return {
                "protocol_breach": None,
                "escalation_return": "plan_reviewer",
                "answer": note,
            }
        # Continue buys a full cycle; the feedback stays for the planner.
        return {"plan_rejections": 0, "escalation_return": "interview", "answer": note}

    async def confirm(state: RunState) -> RunState:
        """Both sides agree there is nothing more to refine — or not yet."""
        proposal = state.get("plan_proposal")
        if proposal is None:
            return {}
        run_id = state["run_id"]
        await emit(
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
        await emit(
            run_id,
            "phase.finished",
            "Confirmed" if str(answer) == PLAN_FILE else "Refining further",
            {"phase": "confirm", "decision": str(answer)},
        )
        return {"plan_decision": str(answer)}

    async def revise(state: RunState) -> RunState:
        """The human wants changes: collect the feedback, re-enter the interview."""
        run_id = state["run_id"]
        await emit(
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
        await emit(run_id, "phase.finished", "Revision received", {"phase": "clarify"})
        return {
            "answer": f"The human reviewed the proposed plan and said: {feedback}",
            "interview_log": [
                *(state.get("interview_log") or []),
                f"Feedback on a proposed plan: {feedback}",
            ],
        }

    async def file(state: RunState) -> RunState:
        """File the confirmed plan on the work tracker, once: one issue per
        item, all carrying the goal title as their grouping label."""
        run_id = state["run_id"]
        proposal = state.get("plan_proposal")
        items = proposal.items if proposal is not None else []
        label = (proposal.goal_title.strip() if proposal is not None else "") or None
        await emit(
            run_id,
            "phase.started",
            f"Filing {len(items)} issue(s)",
            {"phase": "file"},
        )
        tracker = get_issue_tracker(settings)
        links: list[IssueLink] = []
        failures: list[str] = []
        rejected = 0
        for step, item in enumerate(items, start=1):
            title = item.title.strip()
            if not has_acceptance_criteria(item):
                failures.append(f"{title}: not filed, it has no acceptance criteria")
                continue
            try:
                created = await tracker.create_issue(
                    state.get("repo"),
                    title=title,
                    body=issue_body(proposal, step, item),
                    label=label,
                )
            except IssueTrackerError as exc:
                rejected += 1
                failures.append(f"{title}: {exc}")
                continue
            link = IssueLink(
                title=created.title or title,
                url=created.url,
                number=created.number,
                label=created.label or label,
            )
            links.append(link)
            warning = getattr(created, "label_warning", None)
            if warning:
                await emit(
                    run_id,
                    "issue.label_warning",
                    f"{link.title}: {warning}",
                    {
                        "phase": "file",
                        "issue": link.model_dump(mode="json"),
                        "warning": warning,
                    },
                )
            await emit(
                run_id,
                "issue.created",
                f"Filed: {link.title}",
                {"phase": "file", "issue": link.model_dump(mode="json")},
            )
        # Persist what was filed even if a later issue failed: the human must
        # be able to see exactly which issues exist now.
        await store.update_run(run_id, issue_links=links)
        if failures:
            filed = ", ".join(link.url for link in links) or "none"
            lead = (
                "the issue tracker rejected"
                if rejected == len(failures)
                else "could not file"
            )
            raise RuntimeError(
                f"{lead} {len(failures)} of {len(items)} "
                f"issue(s) (filed: {filed}):\n" + "\n".join(failures)
            )
        await emit(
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

    async def done(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        await planner.close_run(run_id)
        await plan_reviewer.close_run(run_id)
        await emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    def after_interview(state: RunState) -> str:
        return "ask" if state.get("question") else "plan_reviewer"

    def after_review(state: RunState) -> str:
        if state.get("question"):
            return "ask"
        if state.get("protocol_breach"):
            return "escalation"
        if state.get("review_approved"):
            return "confirm"
        if (state.get("plan_rejections") or 0) >= settings.attempts:
            return "escalation"
        return "interview"

    def after_escalation(state: RunState) -> str:
        return state.get("escalation_return") or "interview"

    def after_ask(state: RunState) -> str:
        """The answer returns to the asking role's session."""
        if state.get("question_agent") == AgentRole.PLAN_REVIEWER:
            return "plan_reviewer"
        return "interview"

    def after_confirm(state: RunState) -> str:
        decision = str(state.get("plan_decision") or "")
        # An unrecognized value (tampered or legacy state only) falls through
        # to the non-destructive branch: nothing is filed, the human is asked
        # what to change instead.
        return "file" if decision == PLAN_FILE else "revise"

    graph = StateGraph(RunState)
    # Every node checks cancellation on entry; there is no guard phase.
    for name, node in (
        ("prepare", prepare),
        ("interview", interview),
        ("plan_reviewer", review),
        ("ask", ask),
        ("escalation", escalation),
        ("confirm", confirm),
        ("revise", revise),
        ("file", file),
        ("done", done),
    ):
        graph.add_node(name, guarded(name, node))

    graph.add_edge(START, "prepare")
    graph.add_edge("prepare", "interview")
    graph.add_conditional_edges(
        "interview",
        after_interview,
        {"ask": "ask", "plan_reviewer": "plan_reviewer"},
    )
    graph.add_conditional_edges(
        "plan_reviewer",
        after_review,
        {
            "ask": "ask",
            "escalation": "escalation",
            "confirm": "confirm",
            "interview": "interview",
        },
    )
    graph.add_conditional_edges(
        "ask",
        after_ask,
        {"interview": "interview", "plan_reviewer": "plan_reviewer"},
    )
    graph.add_conditional_edges(
        "escalation",
        after_escalation,
        {"interview": "interview", "plan_reviewer": "plan_reviewer"},
    )
    graph.add_conditional_edges(
        "confirm",
        after_confirm,
        {"revise": "revise", "file": "file"},
    )
    # The revision feedback goes back into the same planner session.
    graph.add_edge("revise", "interview")
    graph.add_edge("file", "done")
    graph.add_edge("done", END)

    return graph.compile(checkpointer=checkpointer)
