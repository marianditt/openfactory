"""Execute a claimed run through the LangGraph graph."""

from __future__ import annotations

import logging

from langgraph.types import Command

from ..config import Settings
from ..events import EventRecorder
from ..models import InterruptKind, Run, RunStatus
from ..store import Store
from .graph import GraphDeps, RunCancelled, build_graph

logger = logging.getLogger(__name__)


class GraphRunner:
    def __init__(self, settings: Settings, store: Store, recorder: EventRecorder, agent, checkpointer):
        self.settings = settings
        self.store = store
        self.recorder = recorder
        self.graph = build_graph(
            GraphDeps(settings=settings, store=store, recorder=recorder, agent=agent),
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
            await self._fail(run, str(exc) or exc.__class__.__name__)
            return

        interrupts = result.get("__interrupt__") if isinstance(result, dict) else None
        if interrupts:
            await self._pause(run, result, interrupts[-1])
            return

        updated = await self.store.finish_run(
            run.id,
            RunStatus.SUCCEEDED,
            summary=result.get("summary"),
            plan=result.get("plan"),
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
            plan=result.get("plan"),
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
