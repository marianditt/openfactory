"""Inject the factory-managed OpenCode bundle and parse the result protocol."""

from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

from ..agents.base import AgentResult
from ..config import Settings

SENTINEL = "OPENFACTORY_RESULT:"
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _agent_files(settings: Settings) -> dict[str, str]:
    return {
        ".opencode/agents/factory-builder.md": textwrap.dedent(
            f"""\
            ---
            description: Implements a coding task inside the workspace.
            mode: primary
            model: {settings.coder_model}
            ---

            You are the OpenFactory builder. Understand the task and the repository, then
            implement it. Work only inside the current workspace. Do not push, do not
            change factory-managed files (opencode.json, .opencode/**), and do not access
            anything outside the workspace.

            If — and only if — a single clarification is genuinely required before you can
            implement, ask exactly one question and stop.

            Keep the change focused. Run the relevant tests if they exist.

            Your final line MUST be one of:

            OPENFACTORY_RESULT: {{"status":"done","summary":"<what changed>","changed_files":["<path>"]}}
            OPENFACTORY_RESULT: {{"status":"question","question":"<one question>"}}
            """
        ),
        ".opencode/skills/openfactory/SKILL.md": textwrap.dedent(
            """\
            ---
            name: openfactory
            description: OpenFactory repository conventions and the headless result protocol.
            ---

            # OpenFactory conventions

            - Stay inside the workspace.
            - Prefer small, focused changes with tests.
            - Commit is handled by OpenFactory; do not commit or push yourself.
            - Never modify `opencode.json` or `.opencode/**`; they are factory-managed.
            - End your final answer with an `OPENFACTORY_RESULT:` JSON line.
            """
        ),
        "AGENTS.md": textwrap.dedent(
            """\
            # OpenFactory workspace

            This checkout is managed by OpenFactory. The agent runs in a sandbox with no
            network access except the model gateway. Finish by emitting the
            `OPENFACTORY_RESULT:` sentinel documented in `.opencode/skills/openfactory/SKILL.md`.
            """
        ),
    }


def _opencode_config(settings: Settings) -> dict:
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": settings.coder_model,
        "default_agent": "factory-builder",
        "update": "disable",
        "permissions": [
            {"action": "*", "resource": "*", "effect": "allow"},
            {"action": "external_directory", "resource": "*", "effect": "deny"},
            {"action": "read", "resource": ".git/**", "effect": "deny"},
            {"action": "edit", "resource": ".git/**", "effect": "deny"},
            {"action": "edit", "resource": ".opencode/**", "effect": "deny"},
            {"action": "edit", "resource": "opencode.json", "effect": "deny"},
            {"action": "edit", "resource": "opencode.jsonc", "effect": "deny"},
            {"action": "webfetch", "resource": "*", "effect": "deny"},
            {"action": "websearch", "resource": "*", "effect": "deny"},
            {"action": "shell", "resource": "git push *", "effect": "deny"},
            {"action": "shell", "resource": "sudo *", "effect": "deny"},
        ],
        "providers": {
            "factory": {
                "name": "OpenFactory Gateway",
                "env": ["OPENFACTORY_LLM_KEY"],
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": settings.sandbox_litellm_base_url,
                    "apiKey": "{env:OPENFACTORY_LLM_KEY}",
                },
                "models": {
                    "coder": {"modelID": "coder", "name": "Factory Coder"},
                },
            }
        },
    }


def write_bundle(workspace: Path, settings: Settings) -> None:
    (workspace / "opencode.json").write_text(
        json.dumps(_opencode_config(settings), indent=2), encoding="utf-8"
    )
    for relative, content in _agent_files(settings).items():
        target = workspace / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _stream_text(text: str) -> str:
    """Pull assistant text out of `opencode run --format json` NDJSON events."""
    parts: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(payload, dict):
            continue
        part = payload.get("part")
        value = None
        if isinstance(part, dict) and part.get("type") == "text":
            value = part.get("text")
        if value is None:
            value = payload.get("text") or payload.get("content")
        if isinstance(value, str) and value.strip():
            parts.append(value)
    return "\n".join(parts)


def _extract_json(text: str) -> dict | None:
    index = text.rfind(SENTINEL)
    if index != -1:
        tail = text[index + len(SENTINEL) :].strip()
        start = tail.find("{")
        if start != -1:
            decoder = json.JSONDecoder()
            try:
                value, _ = decoder.raw_decode(tail[start:])
                if isinstance(value, dict):
                    return value
            except json.JSONDecodeError:
                pass

    for match in reversed(_FENCED_JSON.findall(text)):
        try:
            value = json.loads(match)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "status" in value:
            return value
    return None


def parse_result(text: str) -> AgentResult:
    streamed = _stream_text(text)
    readable = streamed or text
    payload = _extract_json(readable) or _extract_json(text)
    if payload is None:
        # Degrade gracefully: treat prose as the summary.
        return AgentResult(
            status="done", text=readable, summary=readable.strip() or "Agent finished"
        )

    changed = payload.get("changed_files") or []
    if not isinstance(changed, list):
        changed = [str(changed)]
    return AgentResult(
        status=str(payload.get("status", "done")),
        text=readable,
        question=payload.get("question"),
        summary=payload.get("summary"),
        changed_files=[str(item) for item in changed],
        error=payload.get("error"),
    )
