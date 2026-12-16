"""Headless OpenCode agent executed inside the Docker sandbox.

One persistent session per run. The runner protocol (``open`` / ``send`` /
``close``) maps onto the ``AgentRuntime``: each send starts a fresh container
that continues the same OpenCode session, so a clarification answer, a
failing check report, or a rebase-conflict report arrives with the full
conversation still in context.
"""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from ..config import Settings
from ..connectors.models import switch_model_id
from ..opencode.bundle import OPENCODE_AGENTS, parse_result, write_bundle
from ..sandbox import SandboxError
from .base import AgentHandle, AgentResult, ConflictReport, EmitFn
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


def implement_prompt(task: str, answer: str | None, repo_context: str) -> str:
    return textwrap.dedent(
        f"""\
        Implement the following engineering task in this repository.

        <task>
        {task.strip()}
        </task>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <clarification>
        {answer or "No clarification was needed."}
        </clarification>

        Stay inside the workspace. Do not commit or push. Do not modify
        factory-managed files. Do not run static checks or test suites
        yourself — the factory's automation runs them after you finish and
        delivers the results back to you. Focus on the implementation and
        end with the OPENFACTORY_RESULT line.
        """
    )


def plan_prompt(task: str, answer: str | None, repo_context: str) -> str:
    return textwrap.dedent(
        f"""\
        Refine the following feature idea into a plan of small,
        well-clustered issues.

        <idea>
        {task.strip()}
        </idea>

        <repository_context>
        {repo_context or "No additional context."}
        </repository_context>

        <latest_answer>
        {answer or "No answer yet — this is the first round."}
        </latest_answer>

        This continues an interview: earlier questions and answers are already
        in the session. Consider everything said so far.

        If — and only if — something about the idea is still unclear,
        conflicting, or blocking for planning — anywhere the plan would
        otherwise rest on an implicit assumption —
        ask exactly one focused question and stop.

        Otherwise, break the refined idea into issues. Every issue must be
        small (one focused change), self-contained (the body alone is enough
        to start work), and as brief as possible without losing information.
        Cluster issues by coherent areas of the codebase, and keep each
        cluster's issues in a sensible order.

        Read files for context as needed, but never modify anything. End
        with the OPENFACTORY_RESULT line.
        """
    )


def fix_prompt(report: str) -> str:
    return textwrap.dedent(
        f"""\
        The static checks below failed for the change you just made.
        Fix the failures in this workspace.

        <check_report>
        {report.strip()}
        </check_report>

        The same checks will re-run after your reply; you do not need to run
        them yourself. Make them pass without breaking the original task.
        Stay inside the workspace. Do not commit or push. Do not modify
        factory-managed files. End with the OPENFACTORY_RESULT line.
        """
    )


def conflict_prompt(report: ConflictReport) -> str:
    """The autonomous rebase-conflict resolution prompt.

    A distinct input with distinct rules: the session receives the base/ref
    diagnostics and the conflicted paths, resolves every reported conflict by
    editing workspace files alone, never touches Git, and never asks the
    human anything. The automation owns staging and continuing the rebase
    once the session replies with the done sentinel.
    """
    base = report.base_branch or "the configured base branch"
    base_sha = report.base_sha or "unknown"
    head = report.head_sha or "unknown"
    paths = "\n".join(f"- {path}" for path in report.conflicts) or "- (none reported)"
    output = report.output.strip() or "The rebase reported no further diagnostics."
    return (
        f"""\
The rebase of this workspace onto the latest base stopped with conflicts,
and this round is yours: resolve them autonomously.

<rebase_conflict>
Base branch: {base}
Base sha: {base_sha}
Workspace head: {head}
Conflicted paths:
{paths}

{output}
</rebase_conflict>

The conflicted files in this workspace carry both sides of every conflict,
marked with <<<<<<< / ======= / >>>>>>>. Resolve every reported conflict by
editing those files directly. Preserve the original task's intent and the
upstream base's intent in each merged result — neither side may silently
discard the other.

This round is autonomous and file-editing only:
- Edit workspace files only. Do not run Git in any form — no git add, no git
status, no git rebase, no git commit, no git push, no other git command. The
factory's automation owns staging and continuing the rebase; it runs them
after you finish.
- Do not run static checks or test suites yourself — the factory runs them
after you finish and delivers the results back to you.
- Do not ask the human any question. Make the resolution yourself.

Finish with the normal done sentinel, an OPENFACTORY_RESULT line whose
status is "done".
"""
    )


class OpenCodeAgent:
    def __init__(self, settings: Settings, *, store=None, agent: str = "implementer") -> None:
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
        (`factory/coder`, `factory/planner`).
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
        return await self.runtime.open(run_id, emit=emit)

    async def send(
        self,
        handle: AgentHandle,
        *,
        task: str,
        answer: str | None,
        check_report: str | None,
        conflict_report: ConflictReport | None = None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        model_id = await self._model_id()
        planner = self.agent == "planner"
        if planner:
            # The planner's alias binding; the coder entry keeps its default.
            write_bundle(
                workspace, self.settings, planner_model_id=model_id, agent="planner"
            )
        else:
            write_bundle(workspace, self.settings, model_id=model_id)
        # The most specific input selects the prompt: a rebase conflict is
        # its own autonomous round, never a fix or a first implementation.
        if conflict_report:
            prompt = conflict_prompt(conflict_report)
        elif check_report:
            prompt = fix_prompt(check_report)
        elif planner:
            prompt = plan_prompt(task, answer, repo_context)
        else:
            prompt = implement_prompt(task, answer, repo_context)
        command = self._command(
            OPENCODE_AGENTS[self.agent],
            self.settings.planner_model if planner else self.settings.coder_model,
            handle.session_id,
            prompt,
        )
        await emit(
            "log",
            f"Continuing sandboxed OpenCode session {handle.session_id[:18]}",
            {
                "stream": "system",
                "command": " ".join(command[:-1]) + " <prompt>",
                "fix_round": bool(check_report),
                "conflict_round": bool(conflict_report),
                "model": model_id or ("planner" if planner else "coder"),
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
                workspace,
                run_id=run_id or handle.instance_id,
                emit=emit,
                on_line=on_line,
            )
        except (AgentRuntimeError, SandboxError) as exc:
            return AgentResult(status="error", error=str(exc), text=str(exc))

        if outcome.stderr.strip():
            await emit("log", outcome.stderr.strip()[-4000:], {"stream": "stderr"})
        return self._result(outcome, errors)

    def _result(self, outcome: SendOutcome, errors: list[str]) -> AgentResult:
        stderr_tail = outcome.stderr.strip()[-4000:]
        if outcome.rate_limited:
            detail = (
                errors[-1]
                if errors
                else (stderr_tail or "the gateway rate limited the agent")
            )
            return AgentResult(status="rate_limited", error=detail, text=outcome.stdout)
        if outcome.returncode != 0:
            message = f"opencode exited with code {outcome.returncode}"
            detail = errors[-1] if errors else stderr_tail
            if detail:
                message = f"{message}: {detail}"
            return AgentResult(status="error", error=message, text=outcome.stdout)
        return parse_result(outcome.stdout)

    async def close(self, handle: AgentHandle, *, emit: EmitFn | None = None) -> None:
        await self.runtime.close(handle, emit=emit)
