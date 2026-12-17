"""The plan workflow graph: an interview that ends in filed issues.

    prepare → interview → (ask | confirm) → (revise | file) → done

The planner agent interviews the human — one question per round — about
anything unclear, conflicting, or blocking, until it has nothing material
left to ask; then it proposes a breakdown into small, well-clustered
issues. The `confirm` decision lets the human agree that *both* sides are
done refining before anything leaves the factory. Choosing to refine more
asks what should change (free text) and re-enters the interview, so the
loop closes only when the agent is satisfied *and* the human confirms.

Everything with side effects happens after its interrupt: filing runs
strictly once the human confirmed, so a resume never files an issue twice.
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

from ..agents.base import AgentHandle, AgentRunner
from ..config import Settings
from ..connectors.issues import IssueTrackerError, get_issue_tracker
from ..connectors.repos import get_repo_provider
from ..events import EventRecorder
from ..models import IssueDraft, IssueLink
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


def _validate_drafts(raw: list[dict]) -> list[dict]:
    """Keep only shaped issue drafts; the agent's result protocol is a contract."""
    drafts: list[dict] = []
    for item in raw:
        try:
            draft = IssueDraft.model_validate(
                {
                    "title": str(item.get("title") or "").strip(),
                    "body": str(item.get("body") or "").strip(),
                    "cluster": item.get("cluster"),
                }
            )
        except ValidationError:
            continue
        if not draft.title:
            continue
        drafts.append(draft.model_dump())
    return drafts


def _plan_question(drafts: list[dict], repo: str | None) -> str:
    """Render the proposed breakdown for the confirm decision (plain text)."""
    clusters: dict[str, list[dict]] = {}
    order: list[str] = []
    for draft in drafts:
        cluster = str(draft.get("cluster") or "general")
        if cluster not in clusters:
            clusters[cluster] = []
            order.append(cluster)
        clusters[cluster].append(draft)
    lines = [f"The planner proposes {len(drafts)} issue(s) in {len(order)} cluster(s):"]
    for cluster in order:
        lines.append("")
        lines.append(f"{cluster}:")
        for index, draft in enumerate(clusters[cluster], start=1):
            lines.append(f"{index}. {draft['title']}")
            body = str(draft.get("body") or "").strip()
            if body:
                lines.append(f"   {body[:_BODY_IN_QUESTION]}")
    where = repo or "the default repository"
    lines.append("")
    lines.append(f"File them on {where}?")
    return "\n".join(lines)


def _issue_body(draft: dict, repo: str | None) -> str:
    """The tracker body: the draft alone, with the cluster header."""
    parts: list[str] = []
    cluster = str(draft.get("cluster") or "").strip()
    if cluster:
        parts.append(f"**Cluster: {cluster}**")
    parts.append(str(draft.get("body") or "").strip())
    parts.append("_Drafted by OpenFactory._")
    return "\n\n".join(part for part in parts if part)


def build_plan_graph(deps: PlanGraphDeps, checkpointer):
    settings = deps.settings
    store = deps.store
    recorder = deps.recorder
    planner = deps.planner

    async def emit(run_id: str, type: str, message: str | None = None, data: dict | None = None):
        return await recorder.emit(run_id, type, message=message, data=data or {})

    def handle_of(state: RunState) -> AgentHandle:
        return AgentHandle.from_dict(state.get("agent_handle")) or AgentHandle(
            instance_id=state["run_id"], session_id=""
        )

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
        issue_text = await provider.issue_context(state.get("repo"), state.get("issue"))
        if issue_text:
            context = f"{context}\n\nIssue:\n{issue_text}"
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
        """One interview round: a question, or the issue breakdown."""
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
                # The answer was consumed by this round; the session keeps
                # every earlier question and answer in context.
                "answer": None,
                "question": question,
                "issue_drafts": None,
            }
        if result.status != "done":
            raise RuntimeError(f"the planner returned an unknown status: {result.status}")

        drafts = _validate_drafts(result.issues)
        if not drafts:
            raise RuntimeError("the planner proposed no usable issues")
        await emit(
            run_id,
            "phase.finished",
            f"Breakdown proposed ({len(drafts)} issues)",
            {"phase": "interview", "status": "done", "issues": len(drafts)},
        )
        return {
            "agent_handle": handle.to_dict(),
            "answer": None,
            "question": None,
            "issue_drafts": drafts,
            "summary": result.summary or "Issue breakdown proposed",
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
        drafts = state.get("issue_drafts") or []
        if not drafts:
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
                "question": _plan_question(drafts, state.get("repo")),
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
                    "What should change about the proposed issues? Your answer "
                    "goes back to the planner; answer \"nothing\" to keep them "
                    "as proposed."
                ),
            }
        )
        await emit(run_id, "phase.finished", "Revision received", {"phase": "clarify"})
        return {
            "answer": f"The human reviewed the proposed issues and said: {feedback}"
        }

    async def file(state: RunState) -> RunState:
        """File the confirmed drafts on the work tracker, once."""
        run_id = state["run_id"]
        drafts = state.get("issue_drafts") or []
        await emit(
            run_id,
            "phase.started",
            f"Filing {len(drafts)} issue(s)",
            {"phase": "file"},
        )
        tracker = get_issue_tracker(settings)
        links: list[IssueLink] = []
        failures: list[str] = []
        for draft in drafts:
            title = str(draft.get("title") or "").strip()
            try:
                created = await tracker.create_issue(
                    state.get("repo"),
                    title=title,
                    body=_issue_body(draft, state.get("repo")),
                    cluster=draft.get("cluster"),
                )
            except IssueTrackerError as exc:
                failures.append(f"{title}: {exc}")
                continue
            link = IssueLink(
                title=created.title or title,
                url=created.url,
                number=created.number,
                cluster=created.cluster or draft.get("cluster"),
            )
            links.append(link)
            await emit(
                run_id,
                "issue.created",
                f"Filed: {link.title}",
                {"phase": "file", "issue": link.model_dump(mode="json")},
            )
        # Persist what was filed even if a later draft failed: the human must
        # be able to see exactly which issues exist now.
        await store.update_run(run_id, issue_links=links)
        if failures:
            filed = ", ".join(link.url for link in links) or "none"
            raise RuntimeError(
                f"the issue tracker rejected {len(failures)} of {len(drafts)} "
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
        # Success path: the graph itself closes the persistent session so the
        # checkpointed workflow owns the cleanup. Failure and cancellation
        # paths close it in the runner.
        handle = AgentHandle.from_dict(state.get("agent_handle"))
        if handle is not None:
            try:
                await planner.close(handle)
            except Exception:  # noqa: BLE001 - never fail a finished run here
                await emit(
                    run_id,
                    "log",
                    "Could not close the planner session; the startup reconciler "
                    "will clean it up.",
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
