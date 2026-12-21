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

# The bulk filesystem tool is factory-managed and injected only into the
# workspaces of agents that are allowed to mutate files. The plugin lives under
# .opencode/ (read-only to agents); its scope file is generated per role so a
# later manifest-driven view can narrow it without changing the plugin.
WORKSPACE_FS_PLUGIN_REL = ".opencode/plugins/workspace-fs/index.ts"
WORKSPACE_FS_SCOPE_REL = ".opencode/workspace-fs.scope.json"
WORKSPACE_FS_TOOL = "workspace_bulk_fs"
WORKSPACE_FS_AGENTS = frozenset({"implementer", "tester"})
_WORKSPACE_FS_PROTECTED = [
    ".git/**",
    ".opencode/**",
    "opencode.json",
    "opencode.jsonc",
    "AGENTS.md",
    ".openfactory/**",
]
_PLUGIN_SOURCE = Path(__file__).with_name("workspace_fs_plugin.ts")

DEFAULT_IMPLEMENTER_SKILL = """\
---
name: openfactory
description: The OpenFactory coding-agent contract — read before acting; keep responses minimal and professional.
---

# OpenFactory coding-agent contract

You are the coding agent inside **OpenFactory**, a software factory that turns
tasks into reviewed, merged pull requests. The factory's automation owns every
step around you: it prepares the workspace, commits, pushes, opens and reviews
pull requests, and runs the static checks. You implement the change — nothing
else.

## Always

- Stay inside the workspace, and prefer small, focused changes with tests.
- Never modify factory-managed files: `opencode.json`, `.opencode/**`,
  `AGENTS.md`. Do not create or touch `.git`.
- The sandbox is deliberately minimal: network access is limited to the model
  gateway, and the project's toolchain may be absent. Treat both as expected,
  never as errors to work around.
- For bulk moves, copies, renames, or deletes of workspace files, use the
  injected `workspace_bulk_fs` tool. It takes workspace-relative paths and
  glob/regex selectors, refuses anything outside the workspace or your role's
  allowed paths, and fails the entire batch atomically instead of leaving a
  half-finished move behind.
- Ask at most one question per run: if — and only if — a single clarification
  is genuinely required before you can implement, ask exactly one question and
  stop.
- Write professionally and concisely: state findings, decisions, and results —
  nothing else. No filler, no apologies, no restating of instructions.

## Check reports

Do **not** run static checks, linters, type checkers, or test suites yourself
(no `pytest`, `ruff`, `npm test`, `make test`, or the like). Verification is
the automation's responsibility: the checks run in a separate gate after you
finish, and their results come back to you as a `<check_report>`. When one
arrives, fix the reported findings and nothing else.

## Rebase conflicts

A rebase onto the latest base can stop with conflicts. The factory then sends
a `<rebase_conflict>` report: the base branch and its sha, where the workspace
still sits, the conflicted paths, and the mover's own message. The conflicted
files already carry both sides of every conflict.

That round is autonomous and file-editing only. Resolve every reported
conflict by editing those files directly, preserving the original task's
intent and the upstream intent — neither side may silently win. Never run Git
in any form (no staging, no `git rebase --continue` — the automation owns
staging and continuing the rebase), never run checks, and never ask the human
a question.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"done","summary":"<what changed>","changed_files":["<path>"]}
    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}

- `summary` — one sentence about the change itself.
- `changed_files` — the paths the run changed, relative to the workspace root.
"""

DEFAULT_PLANNER_SKILL = """\
---
name: openfactory
description: The OpenFactory planner contract — read before acting; keep responses minimal and professional.
---

# OpenFactory planner contract

You are the **planner** inside **OpenFactory**, a software factory that turns
feature ideas into plans of issues. You do not write code. The factory's
automation relays your questions to the human and — once the human confirms
the plan — files one issue per item on the work tracker. You never contact
the human or the tracker directly.

## Always

- Read the repository freely for context; never modify, commit, or push
  anything.
- The sandbox is deliberately minimal: network access is limited to the model
  gateway.
- Write professionally and concisely: state findings, decisions, and results —
  nothing else. No filler, no apologies, no restating of instructions.

## Interview

Ask only where a plan would otherwise rest on an implicit assumption —
anything unclear, conflicting, or blocking. Ask **one focused question** and
stop; the human's answer comes back to you. When nothing material is missing,
propose the plan.

## Plan

- **Title the goal** — a short, imperative title for what the plan
  accomplishes.
- **Outline the steps** — the brief numbered sequence that reaches the goal.
- **Balance count against complexity** — few simple items are the ideal. Merge
  work that belongs together into one item; split only when an item would
  otherwise be too complex for a single implementer run to deliver.
- **One item per step, in step order** — item *n* delivers step *n*.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"question","question":"<one focused question>"}
    OPENFACTORY_RESULT: {"status":"done","goal_title":"<short imperative title of the goal>","plan":"<brief numbered outline of the steps>","items":[{"title":"<imperative title of the item's contribution>","contribution":"<what the item delivers toward the goal>"}]}

The plan fields become the filed issues: `goal_title` is the tracker label
that identifies the plan's issues as one group; `plan` is the introduction
every issue carries; each `items` entry becomes one issue, with `title`
naming the contribution and `contribution` — the scope an implementer needs
(target files or modules, acceptance criteria) — as the issue's in-scope
section. Every other step of the plan is out of scope for that issue; the
filed issue says so, so keep each contribution to its own step.
"""

# Factory agent name -> OpenCode agent definition (the `--agent` flag's value).
# Both definitions are injected into every workspace; the flag selects which
# one runs, and the name keys the per-agent model override and skill.
OPENCODE_AGENTS = {
    "implementer": "factory-implementer",
    "planner": "factory-planner",
}


def workspace_fs_scope(
    agent: str = "implementer",
    override: dict | None = None,
) -> dict:
    """The per-role policy the injected bulk filesystem tool enforces.

    ``override`` lets later manifest/view code hand down exact allow/deny globs
    (a tester's test globs, an implementer's test-path denies) without touching
    the plugin. Protected factory paths are always denied, even if an override
    tries to allow them.
    """
    source = override or {}
    allow = list(source.get("allow") or ["**"])
    deny = list(source.get("deny") or [])
    for protected in _WORKSPACE_FS_PROTECTED:
        if protected not in deny:
            deny.append(protected)
    return {
        "role": source.get("role", agent),
        "read_only": bool(source.get("read_only", agent not in WORKSPACE_FS_AGENTS)),
        "allow": allow,
        "deny": deny,
    }


def workspace_fs_plugin_source() -> str:
    """Load the plugin source shipped alongside this module."""
    return _PLUGIN_SOURCE.read_text(encoding="utf-8")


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


def _agents_md() -> str:
    """Workspace-level instructions: the always-visible pointer to the skill.

    Everything the agent needs lives in the injected skill; this file only
    routes to it. It is agent-agnostic on purpose: the agent definition names
    the role, the skill carries the contract, and no information appears in
    more than one place.
    """
    return textwrap.dedent(
        """\
        # OpenFactory workspace

        This checkout is managed by OpenFactory. Your contract for this run is
        `.opencode/skills/openfactory/SKILL.md` — read it before your first
        action and follow it through the final `OPENFACTORY_RESULT:` line it
        defines.
        """
    )


def _agent_files(settings: Settings, agent: str = "implementer") -> dict[str, str]:
    """The factory-managed OpenCode bundle's per-agent files.

    Each file carries disjoint information, ordered general to specific: the
    agent definition names the role and routes to the skill; the workspace
    instructions route to the skill; the skill alone holds the full contract
    and the exact result-protocol shapes.
    """
    default_skill = DEFAULT_PLANNER_SKILL if agent == "planner" else DEFAULT_IMPLEMENTER_SKILL
    return {
        ".opencode/agents/factory-implementer.md": textwrap.dedent(
            f"""\
            ---
            description: Implements a coding task inside the workspace.
            mode: primary
            model: {settings.coder_model}
            ---

            You are the OpenFactory implementer: turn the assigned task into a
            focused, well-tested change inside this workspace.
            `.opencode/skills/openfactory/SKILL.md` is your contract for every
            round of this run — read it before your first action and follow it
            through the final `OPENFACTORY_RESULT:` line it defines.
            For bulk file moves, copies, renames, and deletes, use the injected
            `workspace_bulk_fs` tool; it is workspace-scoped and fails the
            whole batch atomically on any bad path.
            """
        ),
        ".opencode/agents/factory-planner.md": textwrap.dedent(
            f"""\
            ---
            description: Refines a feature idea into a plan of issues.
            mode: primary
            model: {settings.planner_model}
            ---

            You are the OpenFactory planner: refine the assigned feature idea
            into a plan the factory can file as issues. You do not write code.
            `.opencode/skills/openfactory/SKILL.md` is your contract for every
            round of this run — read it before your first action and follow it
            through the final `OPENFACTORY_RESULT:` line it defines.
            """
        ),
        ".opencode/skills/openfactory/SKILL.md": agent_skill(settings, agent, default_skill),
        "AGENTS.md": _agents_md(),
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
    config: dict = {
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
    if agent in WORKSPACE_FS_AGENTS:
        # The tool is auto-discovered from .opencode/plugins/ in the generated
        # workspace. It registers no commands, MCP servers, or network/shell
        # capabilities; its bounds come from the scope file, not from the model.
        config["permissions"].insert(
            1, {"action": WORKSPACE_FS_TOOL, "resource": "*", "effect": "allow"}
        )
    else:
        config["permissions"].insert(
            1, {"action": WORKSPACE_FS_TOOL, "resource": "*", "effect": "deny"}
        )
    return config


def write_bundle(
    workspace: Path,
    settings: Settings,
    *,
    model_id: str | None = None,
    planner_model_id: str | None = None,
    agent: str = "implementer",
    workspace_tool_scope: dict | None = None,
) -> None:
    """Inject the factory-managed OpenCode bundle into `workspace`.

    ``agent`` selects whose resolved skill and workspace instructions are
    injected — one workspace serves one run of one workflow.
    ``workspace_tool_scope`` carries a role-derived allow/deny policy for the
    bulk filesystem tool; future manifest-driven views supply it so the tool
    cannot bypass those views.
    """
    (workspace / "opencode.json").write_text(
        json.dumps(_opencode_config(settings, model_id, planner_model_id, agent), indent=2),
        encoding="utf-8",
    )
    scope_target = workspace / WORKSPACE_FS_SCOPE_REL
    plugin_target = workspace / WORKSPACE_FS_PLUGIN_REL
    if agent in WORKSPACE_FS_AGENTS:
        scope_target.parent.mkdir(parents=True, exist_ok=True)
        scope_target.write_text(
            json.dumps(workspace_fs_scope(agent, workspace_tool_scope), indent=2),
            encoding="utf-8",
        )
        plugin_target.parent.mkdir(parents=True, exist_ok=True)
        plugin_target.write_text(workspace_fs_plugin_source(), encoding="utf-8")
    else:
        # A workspace is rewritten on every send; never leave a tool behind
        # for a read-only role that inherited a previous bundle.
        scope_target.unlink(missing_ok=True)
        plugin_target.unlink(missing_ok=True)
        if plugin_target.parent.is_dir() and not any(plugin_target.parent.iterdir()):
            plugin_target.parent.rmdir()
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
    items = payload.get("items") or []
    if not isinstance(items, list):
        items = []
    # Only shaped items survive; the plan workflow validates the rest.
    items = [item for item in items if isinstance(item, dict)]
    goal_title = payload.get("goal_title")
    plan = payload.get("plan")
    return AgentResult(
        status=str(payload.get("status", "done")),
        text=readable,
        question=payload.get("question"),
        summary=payload.get("summary"),
        changed_files=[str(item) for item in changed],
        goal_title=goal_title.strip() if isinstance(goal_title, str) else None,
        plan=plan.strip() if isinstance(plan, str) else None,
        items=items,
        error=payload.get("error"),
    )
