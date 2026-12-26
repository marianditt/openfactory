"""Headless OpenCode agent executed inside the Docker sandbox.

One persistent session per (run, agent) — the runner is role-specific. The
runner protocol (``open`` / ``send`` / ``close`` / ``close_run``) maps onto
the ``AgentRuntime``: each send starts a fresh container that continues the
same OpenCode session, so a clarification answer, a failing check report, or
a rebase-conflict report arrives with the full conversation still in context.

Every round's content travels as files — the run dossier
(``openfactory.opencode.dossier``): the argv prompt is constant boilerplate
that names the round's inbox file, and the inbox carries the whole input.
No payload rides argv, so no payload can ever hit the exec argument limit.
"""

from __future__ import annotations

import json
from pathlib import Path

from ..config import Settings
from ..connectors.models import switch_model_id
from ..layout import Layout, LayoutError, parse_layout
from ..opencode import dossier
from ..opencode.bundle import (
    OPENCODE_AGENTS,
    parse_result,
    write_bundle,
)
from ..sandbox import SandboxError
from ..views import READ_ONLY_ROLES, ViewError, copy_back, project, workspace_scope
from .base import (
    AgentFailure,
    AgentHandle,
    AgentResult,
    AgentRole,
    AgentSend,
    EmitFn,
)
from .runtime import AgentRuntime, AgentRuntimeError, SendOutcome


def _error_message(payload: object) -> str | None:
    """Return the message from an OpenCode NDJSON error event, if any."""
    if not isinstance(payload, dict) or payload.get("type") != "error":
        return None
    detail = payload.get("error")
    message = detail.get("message") if isinstance(detail, dict) else detail
    if isinstance(message, str) and message.strip():
        return message.strip()
    return None


class OpenCodeAgent:
    def __init__(
        self, settings: Settings, *, store=None, agent: AgentRole = AgentRole.IMPLEMENTER
    ) -> None:
        if agent not in OPENCODE_AGENTS:
            raise ValueError(
                f"unknown factory agent {agent!r} (choose from {sorted(OPENCODE_AGENTS)})"
            )
        self.settings = settings
        self.store = store
        self.agent = agent
        self.runtime = AgentRuntime(settings, store=store)

    async def _model_id(self) -> str | None:
        """The gateway model for this run's sends.

        The operator's per-agent choice (database) wins over the connector
        default; it rides the gateway's `switch/` namespace so no gateway
        restart is needed. The OpenCode alias stays stable per agent
        (`factory/<role>` for every role in the roster).
        """
        if self.store is None:
            return None
        chosen = await self.store.get_agent_model(self.agent)
        if not chosen:
            return None
        return switch_model_id(chosen)

    def _command(self, agent: str, model: str, session_id: str, prompt: str) -> list[str]:
        return [
            "opencode",
            "run",
            "--standalone",
            "--archived",
            "--auto",
            "--format",
            "json",
            "--session",
            session_id,
            "--agent",
            agent,
            "--model",
            model,
            prompt,
        ]

    async def open(self, run_id: str, *, emit: EmitFn) -> AgentHandle:
        return await self.runtime.open(run_id, emit=emit, agent=self.agent)

    def _layout(self, workspace: Path) -> Layout:
        """The declared layout this role's view is derived from.

        Parsing alone — never the full validation — because `prepare`
        already validated the tree and this re-read happens mid-run, while
        the run itself is changing it. The read-only roles see everything
        whatever the manifest says, so a manifest broken mid-run (a rebase
        conflict inside it) never stops the hub from routing the repair. The
        writing roles' barrier *is* the manifest: without it there is no
        view to build, and the error propagates.
        """
        try:
            return parse_layout(workspace)
        except LayoutError:
            if self.agent in READ_ONLY_ROLES:
                return Layout(apps=())
            raise

    def _failure(self, exc: Exception) -> AgentFailure:
        return AgentFailure(status="error", agent=self.agent, error=str(exc), text=str(exc))

    async def send(
        self,
        handle: AgentHandle,
        *,
        request: AgentSend,
        emit: EmitFn,
    ) -> AgentResult:
        # The typed input is scoped to this role before any dossier file is
        # written: delegates can never receive a raw gate report, reviewer
        # sections, or a conflict report, and the reviewer never receives
        # a brief.
        input = request.for_role(self.agent)
        model_id = await self._model_id()
        alias = str(self.agent)
        orchestrator = self.agent == AgentRole.ORCHESTRATOR
        try:
            layout = self._layout(input.workspace)
        except LayoutError as exc:
            return self._failure(exc)
        # The dossier carries the round: the run's prompt, the recomputed
        # view, the seeded memory, the orchestrator's peers, and the inbox
        # file that is the round's whole input — the most specific field
        # selects its shape, the orchestrator alone receiving raw reports,
        # reviewer sections, conflict reports, and the previous delegate's
        # report-back. The argv prompt is constant-size boilerplate, so no
        # payload can ever hit the exec argument limit again.
        round_no = dossier.prepare_round(input.workspace, alias, input)
        # The container mounts the role's materialized view, never the
        # workspace: what the view hides does not exist for the agent. The
        # factory's own files live in the view alone, so they can never
        # replace a file the repository tracks under the same name.
        view = project(
            input.workspace,
            layout,
            self.agent,
            self.runtime.view_dir(handle.instance_id, self.agent),
        )
        dossier.publish_round(input.workspace, alias, view.view)
        # This agent's alias binding only: every other agent's entry keeps
        # its default, so a switch never rewrites the whole picker.
        write_bundle(
            view.view,
            self.settings,
            model_bindings={alias: model_id} if model_id else None,
            agent=self.agent,
            workspace_tool_scope=workspace_scope(self.agent, layout),
        )
        command = self._command(
            OPENCODE_AGENTS[self.agent],
            self.settings.model_alias_for(self.agent),
            handle.session_id,
            dossier.frame_prompt(alias, round_no),
        )
        await emit(
            "log",
            f"Continuing sandboxed OpenCode session {handle.session_id[:18]}",
            {
                "stream": "system",
                "command": " ".join(command[:-1]) + " <prompt>",
                "round": round_no,
                "inbox": dossier.inbox_relpath(alias, round_no),
                "fix_round": bool(input.check_report) and orchestrator,
                "conflict_round": bool(input.conflict_report) and orchestrator,
                "model": model_id or alias,
            },
        )

        errors: list[str] = []

        async def on_line(line: str) -> None:
            if not line.strip():
                return
            # NDJSON events are mostly noise; surface the human-readable parts.
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                await emit("log", line, {"stream": "opencode"})
                return
            error = _error_message(payload)
            if error:
                errors.append(error)
                await emit("error", error, {"stream": "opencode"})
                return
            if payload.get("type") == "error":
                return
            part = payload.get("part")
            text = None
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
            if text is None:
                text = payload.get("text") or payload.get("content")
            if isinstance(text, str) and text.strip():
                await emit("log", text.strip(), {"stream": "opencode"})

        try:
            outcome = await self.runtime.send(
                handle,
                command,
                view.view,
                run_id=input.run_id or handle.instance_id,
                emit=emit,
                on_line=on_line,
            )
        except (AgentRuntimeError, SandboxError) as exc:
            result: AgentResult = self._failure(exc)
        else:
            if outcome.stderr.strip():
                await emit("log", outcome.stderr.strip()[-4000:], {"stream": "stderr"})
            result = self._result(outcome, errors)
        # Whatever the round wrote crosses back even when it failed: a retry
        # rebuilds the view from the workspace and must find the work done.
        dossier.collect_memory(input.workspace, alias, view.view)
        try:
            copy_back(view)
        except (ViewError, OSError) as exc:
            result = self._failure(exc)
        # The outbox is the round's archive — what the agent sent, where it
        # went, and the memory it left behind — written by the factory from
        # the parsed result, never by the agent.
        dossier.write_outbox(input.workspace, alias, round_no, result)
        return result

    def _result(self, outcome: SendOutcome, errors: list[str]) -> AgentResult:
        stderr_tail = outcome.stderr.strip()[-4000:]
        if outcome.rate_limited:
            detail = (
                errors[-1]
                if errors
                else (stderr_tail or "the gateway rate limited the agent")
            )
            return AgentFailure(
                status="rate_limited",
                agent=self.agent,
                error=detail,
                text=outcome.stdout,
            )
        if outcome.returncode != 0:
            detail = errors[-1] if errors else (stderr_tail or "the agent failed")
            return AgentFailure(
                status="error", agent=self.agent, error=detail, text=outcome.stdout
            )
        return parse_result(outcome.stdout, agent=self.agent)
