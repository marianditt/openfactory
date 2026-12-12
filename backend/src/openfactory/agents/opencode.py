"""Headless OpenCode agent executed inside the Docker sandbox."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path

from ..config import Settings
from ..opencode.bundle import parse_result, write_bundle
from ..opencode.gateway import GatewayKeyError, GatewayKeyManager
from ..sandbox import DockerSandbox, SandboxError
from .base import AgentResult, EmitFn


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
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.sandbox = DockerSandbox(settings)
        self.keys = GatewayKeyManager(settings)

    def _command(self, agent: str, model: str, prompt: str) -> list[str]:
        return [
            "opencode",
            "run",
            "--standalone",
            "--archived",
            "--auto",
            "--format",
            "json",
            "--agent",
            agent,
            "--model",
            model,
            prompt,
        ]

    async def _run(
        self,
        *,
        agent: str,
        model: str,
        prompt: str,
        workspace: Path,
        run_id: str,
        emit: EmitFn,
    ) -> AgentResult:
        write_bundle(workspace, self.settings)
        command = self._command(agent, model, prompt)
        await emit(
            "log",
            f"Starting sandboxed OpenCode ({agent})",
            {"stream": "system", "command": " ".join(command[:-1]) + " <prompt>"},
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
            gateway_key = await self.keys.issue(run_id or "run", agent)
        except GatewayKeyError as exc:
            await emit("log", str(exc), {"stream": "system"})
            return AgentResult(status="error", error=str(exc), text=str(exc))

        try:
            result = await self.sandbox.run(
                workspace,
                command,
                run_id=run_id,
                on_line=on_line,
                llm_key=gateway_key.key,
            )
        except SandboxError as exc:
            return AgentResult(status="error", error=str(exc), text=str(exc))
        finally:
            await self.keys.revoke(gateway_key)

        if result.stderr.strip():
            await emit("log", result.stderr.strip()[-4000:], {"stream": "stderr"})
        if result.returncode != 0:
            message = f"opencode exited with code {result.returncode}"
            detail = errors[-1] if errors else result.stderr.strip()[-4000:]
            if detail:
                message = f"{message}: {detail}"
            await emit("log", message, {"stream": "system"})
            return AgentResult(status="error", error=message, text=result.stdout)

        return parse_result(result.stdout, phase="plan" if "planner" in agent else "code")

    async def plan(
        self,
        *,
        task: str,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        prompt = textwrap.dedent(
            f"""\
            Plan the following engineering task for this repository.

            <task>
            {task.strip()}
            </task>

            <repository_context>
            {repo_context or "No additional context."}
            </repository_context>

            Read what you need. Do not edit files. If one clarification is genuinely
            required, ask exactly one question. End with the OPENFACTORY_RESULT line.
            """
        )
        result = await self._run(
            agent="factory-planner",
            model=self.settings.planner_model,
            prompt=prompt,
            workspace=workspace,
            run_id=run_id,
            emit=emit,
        )
        if result.status == "done":
            result.status = "plan"
        if result.status == "plan" and not result.plan:
            result.plan = result.text.strip() or None
        return result

    async def implement(
        self,
        *,
        task: str,
        plan: str | None,
        answer: str | None,
        workspace: Path,
        repo_context: str,
        emit: EmitFn,
        run_id: str = "",
    ) -> AgentResult:
        prompt = textwrap.dedent(
            f"""\
            Implement the following engineering task in this repository.

            <task>
            {task.strip()}
            </task>

            <plan>
            {plan or "No plan was produced; decide on a sensible approach."}
            </plan>

            <clarification>
            {answer or "No clarification was needed."}
            </clarification>

            Stay inside the workspace. Do not commit or push. Do not modify
            factory-managed files. Run relevant tests if present. End with the
            OPENFACTORY_RESULT line.
            """
        )
        return await self._run(
            agent="factory-builder",
            model=self.settings.coder_model,
            prompt=prompt,
            workspace=workspace,
            run_id=run_id,
            emit=emit,
        )
