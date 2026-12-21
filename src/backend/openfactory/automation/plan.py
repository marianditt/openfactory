"""The plan workflow graph: an interview that ends in filed issues.

    prepare → interview → (ask | confirm) → (revise | file) → done

The planner agent interviews the human — one question per round — about
anything unclear, conflicting, or blocking, until it has nothing material
left to ask; then it proposes a plan: a titled goal, a brief numbered
outline, and one item per step. The `confirm` decision lets the human agree
that *both* sides are done refining before anything leaves the factory.
Choosing to refine more asks what should change (free text) and re-enters
the interview, so the loop closes only when the agent is satisfied *and*
the human confirms.

Everything with side effects happens after its interrupt: filing runs
strictly once the human confirmed, so a resume never files an issue twice.
Each item becomes one tracker issue — a tracker-safe label derived from the goal
title as the grouping label, the plan outline as the introduction, the item's
contribution as the in-scope section, and every other step fenced out as other
issues' work.
Issues are created through the pluggable issue-tracker connector — the
graph never talks to GitHub directly, so Jira/Azure-style connectors can
register later without touching this file.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from ..agents.base import PLANNER, AgentHandle, AgentResult, AgentRunner
from ..config import Settings
from ..connectors.issues import IssueTrackerError, get_issue_tracker
from ..connectors.repos import get_repo_provider
from ..events import EventRecorder
from ..models import IssueLink, PlanProposal
from ..store import Store
from .graph import RunCancelled, _repo_context
from .state import RunState

# Choices offered by the `confirm` decision. The human answers with one of
# these exact strings — the cockpit renders them as buttons and the respond
# API refuses anything else. Nothing here is destructive: filing creates
# issues, and refusing to file destroys nothing.
PLAN_FILE = "File the issues"
PLAN_REVISE = "Keep refining"
PLAN_CHOICES = [PLAN_FILE, PLAN_REVISE]
PLAN_DESTRUCTIVE: list[str] = []

# How much of each issue body the confirm question carries.
_BODY_IN_QUESTION = 400


@dataclass
class PlanGraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    planner: AgentRunner


def _validate_proposal(result: AgentResult) -> dict | None:
    """Keep only a shaped plan proposal; the result protocol is a contract.

    The whole proposal validates at once: the items are the steps of one
    outline, so a malformed item must not silently drop a step from the plan.
    """
    items = [
        {
            "title": str(item.get("title") or "").strip(),
            "contribution": str(item.get("contribution") or "").strip(),
        }
        for item in result.items
        if isinstance(item, dict)
    ]
    try:
        proposal = PlanProposal.model_validate(
            {
                "goal_title": str(result.goal_title or "").strip(),
                "plan": str(result.plan or "").strip(),
                "items": items,
            }
        )
    except ValidationError:
        return None
    return proposal.model_dump()


def _plan_question(proposal: dict, repo: str | None) -> str:
    """Render the proposed plan for the confirm decision (plain text)."""
    items = proposal.get("items") or []
    lines = [
        f"Goal: {proposal.get('goal_title')}",
        "",
        "Plan:",
        str(proposal.get("plan") or "").strip(),
        "",
        f"{len(items)} issue(s), one per plan step:",
    ]
    for index, item in enumerate(items, start=1):
        lines.append(f"{index}. {item['title']}")
        contribution = str(item.get("contribution") or "").strip()
        if contribution:
            lines.append(f"   {contribution[:_BODY_IN_QUESTION]}")
    where = repo or "the default repository"
    lines.append("")
    lines.append(f"File them on {where}?")
    return "\n".join(lines)


def _issue_body(proposal: dict, step: int, item: dict) -> str:
    """The tracker body: the plan as the introduction, the item's
    contribution as the in-scope section, and the other steps fenced out."""
    parts = [
        f"## Plan: {proposal.get('goal_title')}",
        "",
        str(proposal.get("plan") or "").strip(),
        "",
        "## In scope",
        "",
        str(item.get("contribution") or "").strip(),
        "",
        "## Out of scope",
        "",
        f"This issue delivers step {step} of the plan only. Every other step "
        "is out of scope here and is delivered by this plan's other issues.",
        "",
        "_Drafted by OpenFactory._",
    ]
    return "\n".join(parts)


def build_plan_graph(deps: PlanGraphDeps, checkpointer):
    settings = deps.settings
    store = deps.store
    recorder = deps.recorder
    planner = deps.planner

    async def emit(run_id: str, type: str, message: str | None = None, data: dict | None = None):
        return await recorder.emit(run_id, type, message=message, data=data or {})

    def handle_of(state: RunState, role: str = PLANNER) -> AgentHandle:
        """The role's checkpointed handle, or a fresh one for its instance.

        The role-keyed map is the source of truth; `agent_handle` keeps the
        workflow owner's handle for checkpoints written before the map
        existed, so an in-flight upgrade resumes unchanged.
        """
        handle = AgentHandle.from_dict((state.get("agent_handles") or {}).get(role))
        if handle is None:
            handle = AgentHandle.from_dict(state.get("agent_handle"))
        return handle or AgentHandle(
            instance_id=state["run_id"], session_id="", agent=role
        )

    def handles_of(state: RunState) -> list[AgentHandle]:
        """Every agent handle the checkpoint carries, deduplicated by role."""
        found: dict[str, AgentHandle] = {}
        for role, payload in (state.get("agent_handles") or {}).items():
            handle = AgentHandle.from_dict(payload)
            if handle is not None:
                found[str(role)] = handle
        legacy = AgentHandle.from_dict(state.get("agent_handle"))
        if legacy is not None:
            found.setdefault(legacy.agent or PLANNER, legacy)
        return list(found.values())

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
        context = _repo_context(workspace)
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
            "repo_context": context,
        }

    async def interview(state: RunState) -> RunState:
        """One interview round: a question, or the plan proposal."""
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Refining the idea", {"phase": "interview"})

        async def agent_emit(*args, **kwargs):
            return await emit(run_id, *args, **kwargs)

        # The session persists across rounds; the handle rides the state.
        handle = await planner.open(run_id, emit=agent_emit)
        result = None
        for attempt in range(settings.agent_rate_limit_retries + 1):
            result = await planner.send(
                handle,
                task=state["task"],
                answer=state.get("answer"),
                check_report=None,
                workspace=Path(state["workspace"]),
                repo_context=state.get("repo_context") or "",
                emit=agent_emit,
                run_id=run_id,
            )
            if result.status != "rate_limited":
                break
            if attempt < settings.agent_rate_limit_retries:
                wait = settings.agent_rate_limit_backoff * (attempt + 1)
                await emit(
                    run_id,
                    "log",
                    f"Rate limited; retrying in {wait}s",
                    {"stream": "system", "retry": attempt + 1},
                )
                await asyncio.sleep(wait)
        if result is not None and result.status == "rate_limited":
            raise RuntimeError(
                result.error or "the planner stayed rate-limited; try again later"
            )
        if result.status == "error":
            raise RuntimeError(result.error or "the planner failed")
        if result.status == "question":
            question = result.question or result.text or "Could you clarify the idea?"
            await emit(
                run_id,
                "phase.finished",
                "Waiting for your answer",
                {"phase": "interview", "status": "question"},
            )
            return {
                "agent_handle": handle.to_dict(),
                # Role-keyed: the planner's session of this run, so the
                # human's answer resumes this same session after the pause.
                "agent_handles": {
                    **(state.get("agent_handles") or {}),
                    PLANNER: handle.to_dict(),
                },
                # The answer was consumed by this round; the session keeps
                # every earlier question and answer in context.
                "answer": None,
                "question": question,
                # Who asked: the resume routes the answer back into the
                # asking role's session.
                "question_agent": PLANNER,
                "plan_proposal": None,
            }
        if result.status != "done":
            raise RuntimeError(f"the planner returned an unknown status: {result.status}")

        proposal = _validate_proposal(result)
        if proposal is None:
            raise RuntimeError("the planner proposed no usable plan")
        items = proposal["items"]
        await emit(
            run_id,
            "phase.finished",
            f"Plan proposed ({len(items)} issue(s))",
            {"phase": "interview", "status": "done", "issues": len(items)},
        )
        return {
            "agent_handle": handle.to_dict(),
            "agent_handles": {
                **(state.get("agent_handles") or {}),
                PLANNER: handle.to_dict(),
            },
            "answer": None,
            "question": None,
            "question_agent": None,
            "plan_proposal": proposal,
            # The goal title names the plan; it is the run's summary line.
            "summary": result.summary or result.goal_title or "Plan proposed",
        }

    async def ask(state: RunState) -> RunState:
        """Relay one planner question to the human."""
        question = state.get("question")
        if not question:
            return {"answer": None}
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Interview question", {"phase": "clarify"})
        answer = interrupt(
            {
                "kind": "agent_question",
                "title": "The planner has a question",
                "question": question,
            }
        )
        await emit(run_id, "phase.finished", "Answered", {"phase": "clarify"})
        return {"answer": str(answer)}

    async def confirm(state: RunState) -> RunState:
        """Both sides agree there is nothing more to refine — or not yet."""
        proposal = state.get("plan_proposal") or {}
        if not proposal:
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
                "kind": "graph_decision",
                "title": "Confirm the issue plan",
                "question": _plan_question(proposal, state.get("repo")),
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
            "answer": f"The human reviewed the proposed plan and said: {feedback}"
        }

    async def file(state: RunState) -> RunState:
        """File the confirmed plan on the work tracker, once: one issue per
        item, all carrying the goal title as their grouping label."""
        run_id = state["run_id"]
        proposal = state.get("plan_proposal") or {}
        items = proposal.get("items") or []
        label = str(proposal.get("goal_title") or "").strip() or None
        await emit(
            run_id,
            "phase.started",
            f"Filing {len(items)} issue(s)",
            {"phase": "file"},
        )
        tracker = get_issue_tracker(settings)
        links: list[IssueLink] = []
        failures: list[str] = []
        for step, item in enumerate(items, start=1):
            title = str(item.get("title") or "").strip()
            try:
                created = await tracker.create_issue(
                    state.get("repo"),
                    title=title,
                    body=_issue_body(proposal, step, item),
                    label=label,
                )
            except IssueTrackerError as exc:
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
            raise RuntimeError(
                f"the issue tracker rejected {len(failures)} of {len(items)} "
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
            "issue_links": [link.model_dump(mode="json") for link in links],
            "summary": f"{summary} — {len(links)} issue(s) filed",
        }

    async def done(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        # Success path: the graph itself closes every persistent session it
        # checkpointed — each agent's instance of the run — so the workflow
        # owns the cleanup. Failure and cancellation paths close in the
        # runner; anything still left over is reconciled at startup.
        for handle in handles_of(state):
            try:
                await planner.close(handle)
            except Exception:  # noqa: BLE001 - never fail a finished run here
                await emit(
                    run_id,
                    "log",
                    f"Could not close the {handle.agent} agent session; the "
                    "startup reconciler will clean it up.",
                    {"stream": "system"},
                )
        await emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    def after_interview(state: RunState) -> str:
        return "ask" if state.get("question") else "confirm"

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
        ("ask", ask),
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
        {"ask": "ask", "confirm": "confirm"},
    )
    graph.add_edge("ask", "interview")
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
