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

DEFAULT_IMPLEMENTER_SKILL = """\
---
name: openfactory
description: OpenFactory agent conventions — sandbox rules, the checks policy, and the result protocol.
---

# OpenFactory conventions

You are an agent operating inside **OpenFactory**, a software factory: it turns
tasks into reviewed, merged pull requests. The factory's automation drives the
workflow around you — it prepares the workspace, commits, pushes, opens and
reviews pull requests, and runs the static checks. You never do any of that
yourself.

- You run in an isolated sandbox with only the workspace mounted; network
  access is limited to the model gateway.
- The sandbox may not contain this project's toolchain. That is normal, not an
  error.
- Stay inside the workspace. Prefer small, focused changes with tests.
- Never modify factory-managed files: `opencode.json`, `.opencode/**`,
  `AGENTS.md`. Do not create or touch `.git`.
- Do not commit or push; the factory owns those steps.

## Checks are run for you — never by you

Do **not** run static checks, linters, formatters, type checkers, or test
suites yourself (no `pytest`, `ruff`, `npm test`, `make test`, and the like).
Verification is the automation's responsibility, not yours: the factory runs
the checks in a separate gate after you finish and hands the results back to
you as a `<check_report>`. When you receive one, fix the reported findings and
nothing else.

## Result protocol

End your final answer with an `OPENFACTORY_RESULT:` JSON line (see the
implementer agent definition for the exact shapes).
"""

# Backwards-compatible name for plugins and older imports.
DEFAULT_BUILDER_SKILL = DEFAULT_IMPLEMENTER_SKILL


def agent_skill(settings: Settings, agent: str, default: str) -> str:
    """Resolve one agent's skill: the operator's file, or the factory default.

    `openfactory up` renders `agents.<name>.skill` from the manifest to
    `<skills_dir>/<name>/SKILL.md`; editing that file applies immediately.
    """
    path = settings.skills_dir / agent / "SKILL.md"
    try:
        if path.is_file():
            content = path.read_text(encoding="utf-8")
            if content.strip():
                return content
    except OSError:
        pass
    return default


def resolved_agent_skills(settings: Settings) -> dict[str, str]:
    """Every agent the factory runs today, with its resolved skill content."""
    return {
        "implementer": agent_skill(settings, "implementer", DEFAULT_IMPLEMENTER_SKILL),
    }


def _agent_files(settings: Settings) -> dict[str, str]:
    return {
        ".opencode/agents/factory-implementer.md": textwrap.dedent(
            f"""\
            ---
            description: Implements a coding task inside the workspace.
            mode: primary
            model: {settings.coder_model}
            ---

            You are the OpenFactory implementer. Understand the task and the repository, then
            implement it. Work only inside the current workspace. Do not push, do not
            change factory-managed files (opencode.json, .opencode/**), and do not access
            anything outside the workspace.

            You are an agent inside a factory: the automation around you commits, pushes,
            opens pull requests, and runs the static checks after you finish. Never run
            checks or test suites yourself — the results are delivered back to you as a
            check report; fix what it reports and nothing else.

            If — and only if — a single clarification is genuinely required before you can
            implement, ask exactly one question and stop.

            Keep the change focused.

            Your final line MUST be one of:

            OPENFACTORY_RESULT: {{"status":"done","summary":"<what changed>","changed_files":["<path>"]}}
            OPENFACTORY_RESULT: {{"status":"question","question":"<one question>"}}
            """
        ),
        ".opencode/skills/openfactory/SKILL.md": agent_skill(
            settings, "implementer", DEFAULT_IMPLEMENTER_SKILL
        ),
        "AGENTS.md": textwrap.dedent(
            """\
            # OpenFactory workspace

            This checkout is managed by OpenFactory. You are the factory's coding agent:
            the automation around you commits, pushes, opens pull requests, and runs the
            static checks — never do those yourself. The sandbox has no network access
            except the model gateway, and may lack the project's toolchain; checks run in
            a separate gate and their results come back to you as a check report.

            Finish by emitting the `OPENFACTORY_RESULT:` sentinel documented in
            `.opencode/skills/openfactory/SKILL.md`.
            """
        ),
    }


def _opencode_config(settings: Settings, model_id: str | None = None) -> dict:
    """The factory-managed OpenCode config.

    ``model_id`` is the gateway model name behind the stable `factory/coder`
    alias: "coder" for the connector default, or "switch/<model>" when the
    operator switched the agent's model at runtime (persisted in the
    database). OpenCode keeps sending the alias; only the binding changes.
    """
    if model_id:
        coder_entry = {"modelID": model_id, "name": f"Factory Coder ({model_id})"}
    else:
        coder_entry = {"modelID": "coder", "name": "Factory Coder"}
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": settings.coder_model,
        "default_agent": "factory-implementer",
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
                    "coder": coder_entry,
                },
            }
        },
    }


def write_bundle(
    workspace: Path, settings: Settings, *, model_id: str | None = None
) -> None:
    (workspace / "opencode.json").write_text(
        json.dumps(_opencode_config(settings, model_id), indent=2), encoding="utf-8"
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
