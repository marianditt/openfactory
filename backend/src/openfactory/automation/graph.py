"""The run graph.

    intake → plan → clarify → guard → code → commit → done

`clarify` is the only place that pauses. Everything with side effects happens
after it (or after `guard`), so resuming never repeats work.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from ..agents.base import AgentRunner
from ..config import Settings
from ..connectors.repos import get_repo_provider
from ..events import EventRecorder
from ..store import Store
from .state import RunState


class RunCancelled(Exception):
    """Raised by a guard node when the user asks to cancel a running job."""


@dataclass
class GraphDeps:
    settings: Settings
    store: Store
    recorder: EventRecorder
    agent: AgentRunner


def _repo_context(workspace: Path) -> str:
    readme = ""
    for name in ("README.md", "README.rst", "README.txt"):
        candidate = workspace / name
        if candidate.is_file():
            readme = candidate.read_text(encoding="utf-8", errors="replace")[:4000]
            break
    files: list[str] = []
    for path in sorted(workspace.rglob("*")):
        if ".git" in path.parts or len(files) >= 120:
            continue
        if path.is_file():
            files.append(str(path.relative_to(workspace)))
    listing = "\n".join(files)
    return f"Files:\n{listing}\n\nREADME:\n{readme}".strip()


def build_graph(deps: GraphDeps, checkpointer):
    settings = deps.settings
    store = deps.store
    recorder = deps.recorder
    agent = deps.agent

    async def emit(run_id: str, type: str, message: str | None = None, data: dict | None = None):
        return await recorder.emit(run_id, type, message=message, data=data or {})

    async def intake(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Preparing workspace", {"phase": "intake"})
        workspace = (settings.workspaces_dir / run_id).resolve()
        provider = get_repo_provider(settings, state.get("repo"))
        base_sha = await provider.prepare(workspace, state.get("repo"))
        context = _repo_context(workspace)
        await emit(
            run_id,
            "phase.finished",
            "Workspace ready",
            {"phase": "intake", "base_sha": base_sha, "provider": provider.name},
        )
        return {
            "workspace": str(workspace),
            "base_sha": base_sha,
            "repo_context": context,
        }

    async def plan(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Planning", {"phase": "plan"})
        result = await agent.plan(
            task=state["task"],
            workspace=Path(state["workspace"]),
            repo_context=state.get("repo_context") or "",
            emit=lambda *args, **kwargs: emit(run_id, *args, **kwargs),
            run_id=run_id,
        )
        if result.status == "error":
            raise RuntimeError(result.error or "the planner failed")
        question = result.question if result.status == "question" else None
        if result.status == "question" and not question:
            question = "Could you clarify what you want?"
        await emit(
            run_id,
            "phase.finished",
            "Plan ready" if not question else "Waiting for clarification",
            {"phase": "plan", "status": result.status},
        )
        return {"plan": result.plan or result.text, "question": question}

    async def clarify(state: RunState) -> RunState:
        question = state.get("question")
        if not question:
            return {"answer": None}
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Clarification needed", {"phase": "clarify"})
        answer = interrupt(
            {
                "kind": "agent_question",
                "title": "The agent needs a clarification",
                "question": question,
                "plan": state.get("plan"),
            }
        )
        await emit(run_id, "phase.finished", "Clarified", {"phase": "clarify"})
        return {"answer": str(answer)}

    async def guard(state: RunState) -> RunState:
        if await store.is_cancel_requested(state["run_id"]):
            raise RunCancelled("cancelled by user")
        return {}

    async def code(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Implementing", {"phase": "code"})
        result = await agent.implement(
            task=state["task"],
            plan=state.get("plan"),
            answer=state.get("answer"),
            workspace=Path(state["workspace"]),
            repo_context=state.get("repo_context") or "",
            emit=lambda *args, **kwargs: emit(run_id, *args, **kwargs),
            run_id=run_id,
        )
        if result.status == "error":
            raise RuntimeError(result.error or "the builder failed")
        await emit(
            run_id,
            "phase.finished",
            "Implementation ready",
            {"phase": "code", "status": result.status},
        )
        return {"summary": result.summary or result.text or "Change implemented"}

    async def commit(state: RunState) -> RunState:
        run_id = state["run_id"]
        if await store.is_cancel_requested(run_id):
            raise RunCancelled("cancelled by user")
        await emit(run_id, "phase.started", "Committing", {"phase": "commit"})
        workspace = Path(state["workspace"])
        provider = get_repo_provider(settings, state.get("repo"))
        branch, sha = await provider.commit(workspace, f"OpenFactory: {state['task'][:60]}")
        diff, files = await provider.diff(workspace)
        await emit(
            run_id,
            "phase.finished",
            "Committed",
            {
                "phase": "commit",
                "branch": branch,
                "commit_sha": sha,
                "files": files,
                "diff": diff[:200_000],
            },
        )
        return {"branch": branch, "commit_sha": sha, "changed_files": files}

    async def done(state: RunState) -> RunState:
        run_id = state["run_id"]
        await emit(run_id, "phase.started", "Finishing", {"phase": "done"})
        await emit(run_id, "phase.finished", "Done", {"phase": "done"})
        return {}

    graph = StateGraph(RunState)
    graph.add_node("intake", intake)
    graph.add_node("plan", plan)
    graph.add_node("clarify", clarify)
    graph.add_node("guard", guard)
    graph.add_node("code", code)
    graph.add_node("commit", commit)
    graph.add_node("done", done)

    graph.add_edge(START, "intake")
    graph.add_edge("intake", "plan")
    graph.add_edge("plan", "clarify")
    graph.add_edge("clarify", "guard")
    graph.add_edge("guard", "code")
    graph.add_edge("code", "commit")
    graph.add_edge("commit", "done")
    graph.add_edge("done", END)

    return graph.compile(checkpointer=checkpointer)
