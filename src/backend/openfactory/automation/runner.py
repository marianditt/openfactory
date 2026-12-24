"""Execute a claimed run through its workflow's LangGraph graph.

The worker claims runs FIFO regardless of workflow; dispatch happens here —
`run.workflow` selects the graph (and with it the agent role, phases, and
side effects) that executes the run. Both graphs share one state schema,
one checkpointer, and one pause/resume contract, so everything below the
dispatch is workflow-agnostic.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable

from langgraph.types import Command

from ..agents.base import AgentHandle, AgentRole, AgentRunner, get_agent_runner
from ..checks import GateRunner, get_gate_runner
from ..config import Settings
from ..events import EventRecorder
from ..models import InterruptKind, Run, RunStatus, RunWorkflow
from ..sandbox import remove_run_containers
from ..store import Store
from .graph import GraphDeps, RunCancelled, build_graph
from .plan import PlanGraphDeps, build_plan_graph

logger = logging.getLogger(__name__)


class GraphRunner:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        recorder: EventRecorder,
        agent: AgentRunner,
        checkpointer,
        gate: GateRunner | None = None,
        planner: AgentRunner | None = None,
        orchestrator: AgentRunner | None = None,
        tester: AgentRunner | None = None,
        reviewer: AgentRunner | None = None,
        settings_loader: Callable[[], Awaitable[Settings]] | None = None,
    ) -> None:
        self.settings = settings
        self.settings_loader = settings_loader
        self.store = store
        self.recorder = recorder
        self.agent = agent
        # The planner runs the plan workflow; the orchestrator routes and
        # relays briefs, the tester writes the falsifying tests, and the
        # reviewer judges the finished diff — the relay the implement
        # workflow builds on. Constructing them the same way as the
        # implementer keeps every role configurable (per-agent model
        # override, test factory double) without a second wiring path.
        self.planner = planner or get_agent_runner(
            settings, store=store, agent=AgentRole.PLANNER
        )
        self.orchestrator = orchestrator or get_agent_runner(
            settings, store=store, agent=AgentRole.ORCHESTRATOR
        )
        self.tester = tester or get_agent_runner(
            settings, store=store, agent=AgentRole.TESTER
        )
        self.reviewer = reviewer or get_agent_runner(
            settings, store=store, agent=AgentRole.REVIEWER
        )
        self.gate = gate or get_gate_runner(settings)
        self.checkpointer = checkpointer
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
                reviewer=self.reviewer,
                gate=self.gate,
            ),
            self.checkpointer,
        )
        plan_graph = build_plan_graph(
            PlanGraphDeps(
                settings=settings,
                store=self.store,
                recorder=self.recorder,
                planner=self.planner,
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
                    message="Cancellation requested; stopping the run.",
                    data={"stream": "system"},
                )
            except Exception:  # noqa: BLE001 - the log is a nicety, not a need
                logger.debug("could not log the cancellation of run %s", run_id)
            return True

    async def _invoke(self, run: Run, graph_input, graph) -> dict | None:
        """Run the graph to completion, interrupting it on a cancel request.

        Returns the graph result, or `None` when the run was cancelled while
        the graph was still executing.
        """
        config = {"configurable": {"thread_id": run.id}}
        graph_task: asyncio.Task = asyncio.create_task(
            graph.ainvoke(graph_input, config), name=f"graph-{run.id}"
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
        resume_verify = run.resume_verify
        await self.store.update_run(
            run.id, resume=False, resume_interrupt_id=None, resume_verify=False
        )

        if run.resume and run.resume_interrupt_id:
            interrupt = await self.store.get_interrupt(run.resume_interrupt_id)
            if interrupt is None or interrupt.response is None:
                message = "cannot resume: the interrupt or its answer is missing"
                await self._fail(run, message)
                return
            resume = interrupt.response
            if interrupt.kind is InterruptKind.ESCALATION and interrupt.prompt:
                # The human's optional note rides beside the choice; the
                # escalation node unpacks it and hands it to the
                # orchestrator's next round.
                resume = {"choice": interrupt.response, "prompt": interrupt.prompt}
            graph_input = Command(resume=resume)
        elif resume_verify:
            # Verification resume never prompts the agent again: the thread
            # is re-entered at `rebase` below, and `attempts` keeps its
            # count, so a failing gate escalates again immediately.
            await self.recorder.emit(
                run.id,
                "run.resumed_verification",
                message="Resuming cancelled escalation: rebasing and re-running checks/tests",
                data={"mode": "verification"},
            )
            graph_input = None
        else:
            graph_input = {
                "run_id": run.id,
                "task": run.task,
                "repo": run.repo,
                "issue": run.issue,
            }

        try:
            graphs = self.graphs
            if self.settings_loader is not None:
                _, _, graphs = self._build_graphs(await self.settings_loader())
            graph = self._graph_for(run, graphs)
            if resume_verify:
                # Park the checkpointed thread as if `commit` had just
                # finished: the next node is `rebase`, and the thread's
                # state (workspace, commit, attempts, report) is
                # exactly what the gates need. A missing or unreadable
                # checkpoint fails the run through the error path below.
                await graph.aupdate_state(
                    {"configurable": {"thread_id": run.id}},
                    {"resume_verify": True},
                    as_node="commit",
                )
            result = await self._invoke(run, graph_input, graph)
        except RunCancelled:
            await self._cancelled(run)
            return
        except Exception as exc:
            logger.exception("run %s failed", run.id)
            await self._close_session(run)
            await self._fail(run, str(exc) or exc.__class__.__name__)
            return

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

        Success closes the sessions in the graph's final node; failure,
        cancellation, and crashes land here so no key or session directory
        outlives the run. Every agent instance of the run is closed: each
        role's handle the checkpoint carries, then — through the workflow
        owner's ``close_run`` — the whole run directory, which also catches
        a session the graph opened but never checkpointed. Anything still
        left over is reconciled at startup.
        """
        # The session owner follows the workflow: the planner's sessions for
        # plan runs, the implementer's otherwise.
        owner = self.planner if run.workflow == RunWorkflow.PLAN else self.agent
        owner_role = AgentRole.PLANNER if run.workflow == RunWorkflow.PLAN else AgentRole.IMPLEMENTER
        values: dict = {}
        try:
            snapshot = await self._graph_for(run).aget_state(
                {"configurable": {"thread_id": run.id}}
            )
            if snapshot:
                values = snapshot.values or {}
        except Exception:  # noqa: BLE001 - the handles are a nicety, not a need
            values = {}
        handles: dict[str, AgentHandle] = {}
        for role, handle in (values.get("agent_handles") or {}).items():
            if isinstance(handle, AgentHandle) and handle.instance_id == run.id:
                handles[str(role)] = handle
        if str(owner_role) not in handles:
            # The graph never checkpointed a handle (an early crash, a
            # cancel at node entry). The owner's instance is the documented
            # invariant — its instance id IS the run id — so close it anyway,
            # through a handle that names the owner's role.
            handles[str(owner_role)] = AgentHandle(
                instance_id=run.id, session_id="", agent=owner_role
            )
        for role, handle in handles.items():
            try:
                # Each role's session closes through its own runner — the
                # handle names its (run, agent) instance, so any runner
                # could do it, but keeping the close with the role keeps
                # per-role bookkeeping honest. Close is idempotent; unknown
                # roles (tampered state) fall back to the owner.
                closer = {
                    AgentRole.IMPLEMENTER: self.agent,
                    AgentRole.PLANNER: self.planner,
                    AgentRole.ORCHESTRATOR: self.orchestrator,
                    AgentRole.TESTER: self.tester,
                    AgentRole.REVIEWER: self.reviewer,
                }.get(role, owner)
                await closer.close(handle)
            except Exception:
                logger.warning(
                    "could not close the %s session for run %s",
                    role,
                    run.id,
                    exc_info=True,
                )
        try:
            await owner.close_run(run.id)
        except Exception:
            logger.warning(
                "could not sweep the agent sessions for run %s", run.id, exc_info=True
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
