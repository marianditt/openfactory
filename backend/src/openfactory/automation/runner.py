"""Execute a claimed run through the LangGraph graph."""

from __future__ import annotations

import logging

from langgraph.types import Command

from ..agents.base import AgentHandle, AgentRunner
from ..checks import GateRunner, get_gate_runner
from ..config import Settings
from ..events import EventRecorder
from ..models import InterruptKind, Run, RunStatus
from ..store import Store
from .graph import GraphDeps, RunCancelled, build_graph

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
    ) -> None:
        self.settings = settings
        self.store = store
        self.recorder = recorder
        self.agent = agent
        self.gate = gate or get_gate_runner(settings)
        self.graph = build_graph(
            GraphDeps(
                settings=settings,
                store=store,
                recorder=recorder,
                agent=agent,
                gate=self.gate,
            ),
            checkpointer,
        )

    async def _emit_status(self, run_id: str, run: Run) -> None:
        await self.recorder.emit(
            run_id,
            "run.status",
            message=run.status.value,
            data={"status": run.status.value, "run_id": run_id},
        )

    async def execute(self, run: Run) -> None:
        config = {"configurable": {"thread_id": run.id}}
        await self.store.update_run(run.id, resume=False, resume_interrupt_id=None)

        if run.resume and run.resume_interrupt_id:
            interrupt = await self.store.get_interrupt(run.resume_interrupt_id)
            if interrupt is None or interrupt.response is None:
                message = "cannot resume: the interrupt or its answer is missing"
                await self._fail(run, message)
                return
            graph_input = Command(resume=interrupt.response)
        else:
            graph_input = {
                "run_id": run.id,
                "task": run.task,
                "repo": run.repo,
                "issue": run.issue,
            }

        try:
            result = await self.graph.ainvoke(graph_input, config)
        except RunCancelled:
            await self._close_session(run)
            await self.store.cancel_pending_interrupts(run.id)
            updated = await self.store.finish_run(
                run.id, RunStatus.CANCELLED, error="cancelled by user"
            )
            if updated:
                await self.recorder.emit(
                    run.id, "run.status", message="cancelled", data={"status": "cancelled"}
                )
            return
        except Exception as exc:  # noqa: BLE001 - surface any failure to the cockpit
            logger.exception("run %s failed", run.id)
            await self._close_session(run)
            await self._fail(run, str(exc) or exc.__class__.__name__)
            return

        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        if interrupts:
            # A paused run keeps its session on disk; the next send reattaches.
            await self._pause(run, result, interrupts[-1])
            return

        updated = await self.store.finish_run(
            run.id,
            RunStatus.SUCCEEDED,
            summary=result.get("summary"),
            branch=result.get("branch"),
            commit_sha=result.get("commit_sha"),
            base_sha=result.get("base_sha"),
            pr_url=result.get("pr_url"),
            pr_number=result.get("pr_number"),
            pr_state=result.get("pr_state"),
            merged_sha=result.get("merged_sha"),
        )
        if updated:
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
        """Best-effort close of the run's persistent agent session.

        Success closes it in the graph's final node; failure, cancellation,
        and crashes land here so the session's key and directory never
        outlive the run. One documented invariant makes this robust even when
        the graph raised before checkpointing the handle: the instance id IS
        the run id, and close is idempotent. Anything still left over is
        reconciled at startup.
        """
        handle: AgentHandle | None = None
        try:
            snapshot = await self.graph.aget_state(
                {"configurable": {"thread_id": run.id}}
            )
            handle = AgentHandle.from_dict(
                snapshot.values.get("agent_handle") if snapshot else None
            )
        except Exception:  # noqa: BLE001 - the handle is a nicety, not a need
            handle = None
        if handle is None or handle.instance_id != run.id:
            handle = AgentHandle(instance_id=run.id, session_id="")
        try:
            await self.agent.close(handle)
        except Exception:  # noqa: BLE001 - cleanup must not mask the failure
            logger.warning(
                "could not close the agent session for run %s", run.id, exc_info=True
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

    async def _fail(self, run: Run, message: str) -> None:
        await self.store.cancel_pending_interrupts(run.id)
        updated = await self.store.finish_run(run.id, RunStatus.FAILED, error=message)
        await self.recorder.emit(run.id, "error", message=message, level="error")
        if updated:
            await self._emit_status(run.id, updated)
