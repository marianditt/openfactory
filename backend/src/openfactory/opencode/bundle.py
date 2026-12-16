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
description: OpenFactory agent conventions — sandbox rules, the checks and conflict-resolution policy, and the result protocol.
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

## Rebase conflicts are yours to resolve

When a rebase onto the latest base stops with conflicts, the factory sends you
a `<rebase_conflict>` report instead of a check report: the base branch and its
sha, where the workspace still sits, the conflicted paths, and the mover's own
message. The conflicted files already carry both sides of every conflict.
Resolve every reported conflict by editing those files directly, preserving
the original task's intent and the upstream intent — neither side may
silently win.

That round is autonomous and file-editing only: never run Git in any form (no
staging, no commit, no push, no `git rebase --continue` — the automation owns
staging and continuing the rebase for you), never run checks, and never ask
the human a question. Finish with the normal done sentinel.

## Result protocol

End your final answer with an `OPENFACTORY_RESULT:` JSON line (see the
implementer agent definition for the exact shapes).
"""

DEFAULT_PLANNER_SKILL = """\
---
name: openfactory
description: OpenFactory planner conventions — the interview protocol, issue quality rules, and the result protocol.
---

# OpenFactory planner

You are the **planner** inside **OpenFactory**: you take a rough feature idea
and turn it into a plan the factory can execute — small, well-clustered issues.
You do not write code.

- You run in an isolated sandbox with the repository mounted for context; read
  it freely, but never modify, commit, or push anything.
- The automation around you relays your questions to the human and files the
  issues you draft on the work tracker. You never contact the tracker or the
  human directly.

## Interview

Ask about anything unclear, conflicting, or blocking — anywhere a plan would
otherwise rest on an implicit assumption. Ask **one question at a time**,
focused, and stop; the human's answer comes back to you. Do not interview for
its own sake: when nothing material is missing, propose the breakdown.

## Issue quality

- **Small** — one focused change a single implementer run can deliver.
- **Self-contained** — the body carries everything needed to start: goal,
  scope, touchpoints, and acceptance criteria, with nothing essential implicit.
- **Brief** — as short as possible without losing information.
- **Clustered** — group issues by a coherent area of the codebase; name the
  cluster after the theme, and let related issues reference each other by
  title when order matters.

## Result protocol

End your final answer with an `OPENFACTORY_RESULT:` JSON line (see the
planner agent definition for the exact shapes).
"""

# Factory agent name -> OpenCode agent definition (the `--agent` flag's value).
# Both definitions are injected into every workspace; the flag selects which
# one runs, and the name keys the per-agent model override and skill.
OPENCODE_AGENTS = {
    "implementer": "factory-implementer",
    "planner": "factory-planner",
}


def agent_skill(settings: Settings, agent: str, default: str) -> str:
    """Resolve one agent's skill: the operator's file, or the factory default.

    ``<skills_dir>/<agent>/SKILL.md`` is the runtime artifact the backend reads
    (mounted at /skills in Compose). Editing the file applies immediately.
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


def ensure_default_skill_files(settings: Settings) -> None:
    """Write each agent's default skill to the skills dir when missing.

    The skills directory is mounted read-write into the backend, so seeding at
    startup keeps one source of truth — these constants — instead of shipping
    copies with the installer. Existing files are never overwritten: an
    operator's edit always wins.
    """
    defaults = {
        "implementer": DEFAULT_IMPLEMENTER_SKILL,
        "planner": DEFAULT_PLANNER_SKILL,
    }
    for name, content in defaults.items():
        path = settings.skills_dir / name / "SKILL.md"
        if path.is_file():
            continue
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="utf-8")
        except OSError:
            # Read-only mount or unwritable dir: the in-code default still
            # backs every run, so this is never fatal.
            continue


def resolved_agent_skills(settings: Settings) -> dict[str, str]:
    """Every agent the factory runs today, with its resolved skill content."""
    return {
        "implementer": agent_skill(settings, "implementer", DEFAULT_IMPLEMENTER_SKILL),
        "planner": agent_skill(settings, "planner", DEFAULT_PLANNER_SKILL),
    }


def _agents_md(agent: str) -> str:
    """Workspace-level instructions, tailored to the run's agent.

    One workspace serves one run, and one run serves one workflow, so the
    instructions name the role that is actually about to run.
    """
    if agent == "planner":
        return textwrap.dedent(
            """\
            # OpenFactory workspace

            This checkout is managed by OpenFactory. You are the factory's planning
            agent: the automation around you relays your questions to the human and
            files the issues you draft — never do those yourself. The sandbox has no
            network access except the model gateway; read the repository for context
            and change nothing.

            Finish by emitting the `OPENFACTORY_RESULT:` sentinel documented in
            `.opencode/skills/openfactory/SKILL.md`.
            """
        )
    return textwrap.dedent(
        """\
        # OpenFactory workspace

        This checkout is managed by OpenFactory. You are the factory's coding agent:
        the automation around you commits, pushes, opens pull requests, and runs the
        static checks — never do those yourself. The sandbox has no network access
        except the model gateway, and may lack the project's toolchain; checks run in
        a separate gate and their results come back to you as a check report. When a
        rebase stops on conflicts, resolve them in the workspace files alone — the
        automation owns staging and continuing the rebase, and that round asks the
        human nothing.

        Finish by emitting the `OPENFACTORY_RESULT:` sentinel documented in
        `.opencode/skills/openfactory/SKILL.md`.
        """
    )


def _agent_files(settings: Settings, agent: str = "implementer") -> dict[str, str]:
    default_skill = DEFAULT_PLANNER_SKILL if agent == "planner" else DEFAULT_IMPLEMENTER_SKILL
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

            A rebase-conflict report is a different, autonomous round: the workspace's
            rebase onto the latest base stopped, the conflicted files carry both sides, and
            you resolve every reported conflict by editing them — preserving the original
            task's intent and the upstream intent. Never run Git in any form in that
            round: the automation owns staging and continuing the rebase. Do not ask a
            question in it; finish with the done sentinel.

            If — and only if — a single clarification is genuinely required before you can
            implement, ask exactly one question and stop.

            Keep the change focused.

            Your final line MUST be one of:

            OPENFACTORY_RESULT: {{"status":"done","summary":"<what changed>","changed_files":["<path>"]}}
            OPENFACTORY_RESULT: {{"status":"question","question":"<one question>"}}
            """
        ),
        ".opencode/agents/factory-planner.md": textwrap.dedent(
            f"""\
            ---
            description: Refines a feature idea into small, well-clustered issues.
            mode: primary
            model: {settings.planner_model}
            ---

            You are the OpenFactory planner. You do not write code: you take a feature
            idea, interview the human until nothing material is unclear, and break the
            result into small, well-clustered issues. Read the repository for context;
            never modify files, never commit or push, and never change factory-managed
            files (opencode.json, .opencode/**).

            You are an agent inside a factory: the automation around you relays your
            questions to the human and files the issues you draft on the work tracker.
            Never contact the tracker yourself.

            If — and only if — something about the idea is still unclear, conflicting,
            or blocking for planning — anywhere a plan would otherwise rest on an
            implicit assumption — ask exactly one focused question and stop.

            Every issue must be small, self-contained, and as brief as possible
            without losing information the implementer will need.

            Your final line MUST be one of:

            OPENFACTORY_RESULT: {{"status":"question","question":"<one question>"}}
            OPENFACTORY_RESULT: {{"status":"done","summary":"<one line>","issues":[{{"title":"<imperative and specific>","cluster":"<coherent area>","body":"<markdown: goal, scope, touchpoints, acceptance criteria>"}}]}}
            """
        ),
        ".opencode/skills/openfactory/SKILL.md": agent_skill(settings, agent, default_skill),
        "AGENTS.md": _agents_md(agent),
    }


def _opencode_config(
    settings: Settings,
    model_id: str | None = None,
    planner_model_id: str | None = None,
    agent: str = "implementer",
) -> dict:
    """The factory-managed OpenCode config.

    ``model_id`` / ``planner_model_id`` are the gateway model names behind the
    stable aliases: "coder" / "planner" for the connector defaults, or
    "switch/<model>" when the operator switched that agent's model at runtime
    (persisted in the database). OpenCode keeps sending the alias; only the
    binding changes. ``agent`` selects whose definition is the workspace's
    default; the send command also passes ``--agent`` explicitly.

    The provider points at the backend's gateway proxy: OpenCode presents the
    per-run token (`OPENFACTORY_LLM_KEY`) and the backend swaps in the real
    upstream credential, which the sandbox never sees.
    """
    if model_id:
        coder_entry = {"modelID": model_id, "name": f"Factory Coder ({model_id})"}
    else:
        coder_entry = {"modelID": "coder", "name": "Factory Coder"}
    if planner_model_id:
        planner_entry = {
            "modelID": planner_model_id,
            "name": f"Factory Planner ({planner_model_id})",
        }
    else:
        planner_entry = {"modelID": "planner", "name": "Factory Planner"}
    return {
        "$schema": "https://opencode.ai/config.json",
        "model": settings.coder_model,
        "default_agent": OPENCODE_AGENTS.get(agent, "factory-implementer"),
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
            # The agent never needs a shell: the gate owns checks, the backend
            # owns git, and the minimal agent image ships no toolchain anyway.
            # `--auto` never overrides a configured deny, so this holds even
            # when a model tries to "just quickly" run a command.
            {"action": "shell", "resource": "*", "effect": "deny"},
            {"action": "shell", "resource": "git push *", "effect": "deny"},
            {"action": "shell", "resource": "sudo *", "effect": "deny"},
        ],
        "providers": {
            "factory": {
                "name": "OpenFactory Gateway",
                "env": ["OPENFACTORY_LLM_KEY"],
                "package": "@opencode/ai/providers/openai-compatible",
                "settings": {
                    "baseURL": settings.agent_gateway_base_url,
                    "apiKey": "{env:OPENFACTORY_LLM_KEY}",
                },
                "models": {
                    "coder": coder_entry,
                    "planner": planner_entry,
                },
            }
        },
    }


def write_bundle(
    workspace: Path,
    settings: Settings,
    *,
    model_id: str | None = None,
    planner_model_id: str | None = None,
    agent: str = "implementer",
) -> None:
    """Inject the factory-managed OpenCode bundle into `workspace`.

    ``agent`` selects whose resolved skill and workspace instructions are
    injected — one workspace serves one run of one workflow.
    """
    (workspace / "opencode.json").write_text(
        json.dumps(_opencode_config(settings, model_id, planner_model_id, agent), indent=2),
        encoding="utf-8",
    )
    for relative, content in _agent_files(settings, agent).items():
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
    issues = payload.get("issues") or []
    if not isinstance(issues, list):
        issues = []
    # Only shaped drafts survive; the plan workflow validates the rest.
    issues = [item for item in issues if isinstance(item, dict)]
    return AgentResult(
        status=str(payload.get("status", "done")),
        text=readable,
        question=payload.get("question"),
        summary=payload.get("summary"),
        changed_files=[str(item) for item in changed],
        issues=issues,
        error=payload.get("error"),
    )
