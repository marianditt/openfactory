"""Execute a claimed run through its workflow's LangGraph graph.

The worker claims runs by scheduling time regardless of workflow (ADR 0042).
A claimed run executes one graph node at a time (static breakpoints) until it
pauses, finishes, or yields to a queued run. Dispatch happens here —
`run.workflow` selects the graph (and with it the agent role, phases, and
side effects) that executes the run. Both graphs share one state schema,
one checkpointer, and one pause/resume contract, so everything below the
dispatch is workflow-agnostic.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from langgraph.types import Command

from ..agents.base import AgentRole, AgentRunner, get_agent_runner
from ..checks import GateRunner, get_gate_runner
from ..config import Settings
from ..events import EventRecorder
from ..models import Interrupt, InterruptKind, Run, RunStatus, RunWorkflow
from ..quality import QualityGate, get_quality_gate
from ..sandbox import remove_run_containers
from ..store import Store
from .graph import GraphDeps, RunCancelled, build_graph
from .plan import PlanGraphDeps, build_plan_graph

logger = logging.getLogger(__name__)


def _resume_value(interrupt: Interrupt) -> str | dict:
    """What the paused node receives for the human's answer."""
    if interrupt.kind is InterruptKind.ESCALATION:
        # The escalation node unpacks what rides beside the choice: a grant of
        # quality exceptions, or a note for the orchestrator's next round.
        if interrupt.payload.get("granted"):
            return {"choice": interrupt.response, "granted": True}
        if interrupt.prompt:
            return {"choice": interrupt.response, "prompt": interrupt.prompt}
    return interrupt.response


def _thread(run_id: str) -> dict:
    """The checkpointer config of a run's graph thread."""
    return {"configurable": {"thread_id": run_id}}


# Nodes of either graph that only put a question or a decision to the human.
_ASKING_NODES = frozenset({"clarify", "escalation", "ask", "confirm", "revise"})

# What a turn returns when the run went back to the queue.
_YIELDED: dict = {}


def _asks_human(upcoming: tuple[str, ...], state: dict, settings: Settings) -> bool:
    """Whether the next step pauses for the human instead of computing."""
    if "pr_review" in upcoming:
        # The node passes through unless there is a pull request to review.
        return bool(settings.pr_review and state.get("pr_number"))
    return not _ASKING_NODES.isdisjoint(upcoming)


@dataclass
class _RunnerParts:
    """What a `GraphRunner` is built from, in its constructor's order."""

    settings: Settings
    store: Store
    recorder: EventRecorder
    agent: AgentRunner
    checkpointer: Any
    gate: GateRunner | None = None
    planner: AgentRunner | None = None
    orchestrator: AgentRunner | None = None
    tester: AgentRunner | None = None
    implementation_reviewer: AgentRunner | None = None
    settings_loader: Callable[[], Awaitable[Settings]] | None = None
    plan_reviewer: AgentRunner | None = None
    quality_gate: QualityGate | None = None


class GraphRunner:
    def __init__(self, *args, **kwargs) -> None:
        """Takes `_RunnerParts`'s fields, positionally or by name."""
        parts = _RunnerParts(*args, **kwargs)
        settings, store = parts.settings, parts.store
        self.settings = settings
        self.settings_loader = parts.settings_loader
        self.store = store
        self.recorder = parts.recorder
        self.agent = parts.agent
        # The planner runs the plan workflow; the orchestrator routes and
        # relays briefs, the tester writes the falsifying tests, and the
        # implementation reviewer judges the finished diff — the relay the implement
        # workflow builds on. Constructing them the same way as the
        # implementer keeps every role configurable (per-agent model
        # override, test factory double) without a second wiring path.
        self.planner = parts.planner or get_agent_runner(
            settings, store=store, agent=AgentRole.PLANNER
        )
        self.orchestrator = parts.orchestrator or get_agent_runner(
            settings, store=store, agent=AgentRole.ORCHESTRATOR
        )
        self.tester = parts.tester or get_agent_runner(
            settings, store=store, agent=AgentRole.TESTER
        )
        self.implementation_reviewer = parts.implementation_reviewer or get_agent_runner(
            settings, store=store, agent=AgentRole.IMPLEMENTATION_REVIEWER
        )
        self.plan_reviewer = parts.plan_reviewer or get_agent_runner(
            settings, store=store, agent=AgentRole.PLAN_REVIEWER
        )
        self.gate = parts.gate or get_gate_runner(settings)
        self.quality_gate = parts.quality_gate or get_quality_gate(settings)
        self.checkpointer = parts.checkpointer
        self.graph, self.plan_graph, self.graphs = self._build_graphs(settings)

    def _build_graphs(self, settings: Settings):
        graph = build_graph(
            GraphDeps(
                settings=settings,
                store=self.store,
                recorder=self.recorder,
                agent=self.agent,
                orchestrator=self.orchestrator,
                tester=self.tester,
                implementation_reviewer=self.implementation_reviewer,
                gate=self.gate,
                quality_gate=self.quality_gate,
            ),
            self.checkpointer,
        )
        plan_graph = build_plan_graph(
            PlanGraphDeps(
                settings=settings,
                store=self.store,
                recorder=self.recorder,
                planner=self.planner,
                plan_reviewer=self.plan_reviewer,
            ),
            self.checkpointer,
        )
        return graph, plan_graph, {
            RunWorkflow.IMPLEMENT: graph,
            RunWorkflow.PLAN: plan_graph,
        }

    def _graph_for(self, run: Run, graphs: dict | None = None):
        try:
            workflow = RunWorkflow(run.workflow)
        except ValueError:
            workflow = RunWorkflow.IMPLEMENT
        chosen = graphs if graphs is not None else self.graphs
        return chosen.get(workflow, self.graph)

    async def _emit_status(self, run_id: str, run: Run) -> None:
        await self.recorder.emit(
            run_id,
            "run.status",
            message=run.status.value,
            data={"status": run.status.value, "run_id": run_id},
        )

    async def _watch_cancel(self, run_id: str) -> bool:
        """Poll for a cancellation request while the graph is mid-node.

        Nodes check cancellation on entry, not mid-execution, so a run stuck
        inside one long node — an agent in an endless loop, a hung gate —
        would never observe the request. The watcher closes that gap: it completes as
        soon as the flag is seen and `execute` interrupts the graph where it
        stands. It never raises; a failed poll or log is retried or skipped,
        never allowed to hide the request.
        """
        interval = self.settings.cancel_poll_seconds
        while True:
            await asyncio.sleep(interval)
            try:
                requested = await self.store.is_cancel_requested(run_id)
            except Exception:
                logger.debug("cancel poll for run %s failed", run_id, exc_info=True)
                continue
            if not requested:
                continue
            try:
                await self.recorder.emit(
                    run_id,
                    "log",
                    message="Cancellation requested; stopping run",
                    data={"stream": "system"},
                )
            except Exception:  # noqa: BLE001 - the log is a nicety, not a need
                logger.debug("could not log the cancellation of run %s", run_id)
            return True

    async def _invoke(self, run: Run, graph_input, graph) -> dict | None:
        """Run the graph's next node, interrupting it on a cancel request.

        Returns the graph result, or `None` when the run was cancelled while
        the graph was still executing.
        """
        graph_task: asyncio.Task = asyncio.create_task(
            graph.ainvoke(graph_input, _thread(run.id), interrupt_after="*"),
            name=f"graph-{run.id}",
        )
        watcher: asyncio.Task = asyncio.create_task(
            self._watch_cancel(run.id), name=f"cancel-watch-{run.id}"
        )
        try:
            done, _ = await asyncio.wait(
                (graph_task, watcher), return_when=asyncio.FIRST_COMPLETED
            )
        except asyncio.CancelledError:
            # The backend is stopping mid-run. Tear both children down — the
            # graph cancellation also stops the sandbox container — and let
            # the shutdown cancellation propagate; the startup reconciler
            # finishes the run.
            for task in (graph_task, watcher):
                task.cancel()
            await asyncio.gather(graph_task, watcher, return_exceptions=True)
            raise
        finally:
            if not watcher.done():
                watcher.cancel()
            # Reap the watcher so its result or cancellation never leaks.
            await asyncio.gather(watcher, return_exceptions=True)

        if graph_task in done:
            # May raise `RunCancelled` (a node entry saw the request, or the
            # human cancelled at escalation) or a node error; both are handled
            # by the caller.
            return graph_task.result()

        # The watcher won the race: interrupt the in-flight graph. This is
        # the endless-loop case — no node boundary is coming, so the run is
        # stopped where it stands and its sandbox is torn down with it.
        graph_task.cancel()
        try:
            await graph_task
        except (asyncio.CancelledError, RunCancelled):
            pass
        except Exception:
            logger.debug("run %s also raised while being cancelled", run.id, exc_info=True)
        return None

    async def execute(self, run: Run) -> None:
        """Give a claimed run its turn, then close out, pause, or requeue it."""
        # The resume input is spent here: a later turn continues the checkpoint.
        await self.store.update_run(
            run.id,
            resume=False,
            resume_interrupt_id=None,
            resume_verify=False,
            continue_checkpoint=False,
        )
        try:
            result = await self._turn(run)
        except RunCancelled:
            await self._cancelled(run)
            return
        except Exception as exc:
            logger.exception("run %s failed", run.id)
            await self._close_session(run)
            await self._fail(run, str(exc) or exc.__class__.__name__)
            return
        if result is _YIELDED:
            await self._note_yielded(run)
            return
        await self._settle(run, result)

    async def _turn(self, run: Run) -> dict | None:
        """Execute the run, counting its computing time."""
        self.store.start_clock(run.id)
        try:
            return await self._run_graph(run, await self._graph_input(run))
        finally:
            await self.store.stop_clock(run.id)

    async def _graph_input(self, run: Run):
        """What the turn's first step receives; `None` continues the checkpoint."""
        if run.continue_checkpoint:
            await self.recorder.emit(
                run.id, "run.continued", message="Continuing from the last completed step"
            )
            return None
        if run.resume and run.resume_interrupt_id:
            interrupt = await self.store.get_interrupt(run.resume_interrupt_id)
            if interrupt is None or interrupt.response is None:
                raise RuntimeError("cannot resume: the interrupt or its answer is missing")
            return Command(resume=_resume_value(interrupt))
        if run.resume_verify:
            return await self._verification_input(run)
        return {"run_id": run.id, "task": run.task, "repo": run.repo, "issue": run.issue}

    async def _note_yielded(self, run: Run) -> None:
        await self.recorder.emit(
            run.id, "run.yielded", message="Yielded to a run with less computing time"
        )
        await self.recorder.emit(
            run.id,
            "run.status",
            message=RunStatus.QUEUED.value,
            data={"status": RunStatus.QUEUED.value, "run_id": run.id},
        )

    async def _verification_input(self, run: Run) -> None:
        """Verification resume never prompts the agent again: the thread is
        re-entered at `rebase`, and `attempts` keeps its count, so a failing
        gate escalates again immediately. The graph gets no input."""
        await self.recorder.emit(
            run.id,
            "run.resumed_verification",
            message="Resuming verification: rebasing and rerunning checks",
            data={"mode": "verification"},
        )

    async def _run_graph(self, run: Run, graph_input) -> dict | None:
        settings, graphs = self.settings, self.graphs
        if self.settings_loader is not None:
            settings = await self.settings_loader()
            _, _, graphs = self._build_graphs(settings)
        graph = self._graph_for(run, graphs)
        if run.resume_verify:
            # Park the checkpointed thread as if `commit` had just finished:
            # the next node is `rebase`, and the thread's state (workspace,
            # commit, attempts, report) is exactly what the gates need. A
            # missing or unreadable checkpoint fails the run through the
            # caller's error path.
            await graph.aupdate_state(
                _thread(run.id),
                {"resume_verify": True},
                as_node="commit",
            )
        return await self._step_through(run, graph_input, graph, settings)

    async def _step_through(
        self, run: Run, graph_input, graph, settings: Settings
    ) -> dict | None:
        """Run node after node until the graph pauses or ends, or the run yields."""
        while True:
            result = await self._invoke(run, graph_input, graph)
            # A step shorter than the watcher's poll is never polled, and no
            # node entry follows the last one: look again at every boundary.
            if result is None or await self.store.is_cancel_requested(run.id):
                return None
            if result.get("__interrupt__"):
                return result
            upcoming = (await graph.aget_state(_thread(run.id))).next
            if not upcoming:
                return result
            if not _asks_human(upcoming, result, settings) and await self.store.yield_run(run.id):
                return _YIELDED
            graph_input = None

    async def _settle(self, run: Run, result: dict | None) -> None:
        """Close out, pause, or finish a run whose graph call returned."""
        if result is None:
            await self._cancelled(run)
            return

        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        if interrupts:
            if await self.store.is_cancel_requested(run.id):
                # The user asked to stop while the graph was finishing its
                # pause; a cancelled run must not sit waiting on a question.
                await self._cancelled(run)
                return
            # A paused run keeps its session on disk; the next send reattaches.
            await self._pause(run, result, interrupts[-1])
            return
        await self._succeed(run, result)

    async def _succeed(self, run: Run, result: dict) -> None:
        updated = await self.store.finish_run(
            run.id,
            RunStatus.SUCCEEDED,
            summary=result.get("summary"),
            branch=result.get("branch"),
            commit_sha=result.get("commit_sha"),
            pr_url=result.get("pr_url"),
            pr_number=result.get("pr_number"),
            pr_state=result.get("pr_state"),
            merged_sha=result.get("merged_sha"),
            issue_links=result.get("issue_links"),
        )
        if updated:
            if run.workflow == RunWorkflow.PLAN:
                # The plan workflow's artifact is the filed issues, not a diff.
                await self.recorder.emit(
                    run.id,
                    "run.issues",
                    message=f"{len(updated.issue_links)} issue(s) filed",
                    data={
                        "issues": [
                            link.model_dump(mode="json") for link in updated.issue_links
                        ]
                    },
                )
            else:
                await self.recorder.emit(
                    run.id,
                    "artifact.updated",
                    message="Diff ready",
                    data={
                        "files": result.get("changed_files") or [],
                        "branch": result.get("branch"),
                        "commit_sha": result.get("commit_sha"),
                        "pr_url": result.get("pr_url"),
                        "pr_number": result.get("pr_number"),
                        "pr_state": result.get("pr_state"),
                        "merged_sha": result.get("merged_sha"),
                    },
                )
            await self._emit_status(run.id, updated)

    async def _close_session(self, run: Run) -> None:
        """Best-effort close of every persistent agent session the run opened.

        Success closes them in the graph's final node; failure, cancellation,
        and crashes land here. Anything still left over is removed at startup.
        """
        try:
            await self.agent.close_run(run.id)
        except Exception:
            logger.warning(
                "could not delete the conversations of run %s", run.id, exc_info=True
            )

    async def _pause(self, run: Run, result: dict, pending) -> None:
        value = pending.value if hasattr(pending, "value") else pending
        if not isinstance(value, dict):
            value = {"question": str(value)}
        kind_value = value.get("kind", "agent_question")
        try:
            kind = InterruptKind(kind_value)
        except ValueError:
            kind = InterruptKind.AGENT_QUESTION

        title = value.get("title") or "The agent needs input"
        body = value.get("question") or value.get("body")
        interrupt = await self.store.create_interrupt(
            run.id, kind, title, body=body, payload=value
        )
        updated = await self.store.update_run(
            run.id,
            status=RunStatus.NEEDS_INPUT,
            awaiting_interrupt_id=interrupt.id,
            summary=result.get("summary"),
            base_sha=result.get("base_sha"),
            pr_url=result.get("pr_url"),
            pr_number=result.get("pr_number"),
            pr_state=result.get("pr_state"),
        )
        await self.recorder.emit(
            run.id,
            "interrupt.created",
            message=body or title,
            data={"interrupt": interrupt.model_dump(mode="json")},
        )
        if updated:
            await self._emit_status(run.id, updated)

    async def _cancelled(self, run: Run) -> None:
        """Close out a run the user asked to stop, wherever it was interrupted."""
        if not self.settings.testing:
            # The interrupted send stops its own container; this sweeps
            # anything that slipped through (a race with the container start,
            # a cancellation absorbed on the way out of the graph).
            try:
                await remove_run_containers(self.settings, run.id)
            except Exception:
                logger.warning(
                    "could not sweep the sandbox containers for run %s",
                    run.id,
                    exc_info=True,
                )
        await self._close_session(run)
        await self.store.cancel_pending_interrupts(run.id)
        updated = await self.store.finish_run(
            run.id, RunStatus.CANCELLED, error="cancelled by user"
        )
        if updated:
            await self.recorder.emit(
                run.id, "run.status", message="cancelled", data={"status": "cancelled"}
            )

    async def _fail(self, run: Run, message: str) -> None:
        await self.store.cancel_pending_interrupts(run.id)
        updated = await self.store.finish_run(run.id, RunStatus.FAILED, error=message)
        await self.recorder.emit(run.id, "error", message=message, level="error")
        if updated:
            await self._emit_status(run.id, updated)
