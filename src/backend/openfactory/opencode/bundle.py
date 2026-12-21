"""Inject the factory-managed OpenCode bundle and parse the result protocol."""

from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

from ..agents.base import AgentResult
from ..config import Settings
from ..paths import MANIFEST_NAME

SENTINEL = "OPENFACTORY_RESULT:"
_FENCED_JSON = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)

# The bulk filesystem tool is factory-managed and injected only into the
# workspaces of agents that are allowed to mutate files. The plugin lives under
# .opencode/ (read-only to agents); its scope file is generated per role from
# the workspace's layout manifest (see ``openfactory.views``), so the tool's
# bounds are exactly the bounds of the role's view.
WORKSPACE_FS_PLUGIN_REL = ".opencode/plugins/workspace-fs/index.ts"
WORKSPACE_FS_SCOPE_REL = ".opencode/workspace-fs.scope.json"
WORKSPACE_FS_TOOL = "workspace_bulk_fs"
WORKSPACE_FS_AGENTS = frozenset({"implementer", "tester"})
# Factory paths the tool never touches, whatever a role's view says. The
# layout manifest rides in every view but is the contract that *defines* the
# views — a role that could move it could rewrite its own bounds.
_WORKSPACE_FS_PROTECTED = [
    ".git/**",
    ".opencode/**",
    MANIFEST_NAME,
    "opencode.json",
    "opencode.jsonc",
    "AGENTS.md",
    ".openfactory/**",
]
_PLUGIN_SOURCE = Path(__file__).with_name("workspace_fs_plugin.ts")


def _expand_braces(pattern: str) -> list[str]:
    """Expand ``{a,b}`` alternations into one brace-free pattern each.

    The layout's glob engine accepts alternations; OpenCode permission
    resources are plain globs. One declared deny glob that alternates
    (``src/**/*.{ts,tsx}``) therefore becomes one rule per variant, so
    the deny never widens because a matcher did not speak braces.
    """
    start = pattern.find("{")
    if start == -1:
        return [pattern]
    depth = 0
    end = -1
    for index in range(start, len(pattern)):
        if pattern[index] == "{":
            depth += 1
        elif pattern[index] == "}":
            depth -= 1
            if depth == 0:
                end = index
                break
    if end == -1:
        return [pattern]
    parts: list[str] = []
    level = 0
    current: list[str] = []
    for char in pattern[start + 1 : end]:
        if char == "{":
            level += 1
        elif char == "}":
            level -= 1
        if char == "," and level == 0:
            parts.append("".join(current))
            current = []
        else:
            current.append(char)
    parts.append("".join(current))
    expanded: list[str] = []
    for part in parts:
        expanded.extend(_expand_braces(pattern[:start] + part + pattern[end + 1 :]))
    return expanded


def _denied_resources(denied: list[str]) -> list[str]:
    """The view's deny globs as permission resources, alternations expanded."""
    resources: list[str] = []
    for pattern in denied:
        for variant in _expand_braces(str(pattern)):
            if variant not in resources:
                resources.append(variant)
    return resources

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

## The tests are the tester's

Another agent — the tester — owns this run's tests. Every declared test path
is outside your view: you can neither read it nor write it. Never try, never
work around the refusal, and never name a test path in your output. Implement
the drafter's plan in the source it belongs to; the tests that judge your work
are written without you and are not yours to see or touch.

## Always

- Stay inside the workspace, and prefer small, focused changes.
- Never modify factory-managed files: `opencode.json`, `.opencode/**`,
  `AGENTS.md`. Do not create or touch `.git`.
- The sandbox is deliberately minimal: network access is limited to the model
  gateway, and the project's toolchain may be absent. Treat both as expected,
  never as errors to work around.
- For bulk moves, copies, renames, or deletes of workspace files, use the
  injected `workspace_bulk_fs` tool. It takes workspace-relative paths and
  glob/regex selectors, refuses anything outside the workspace or your role's
  allowed paths, and fails the entire batch atomically instead of leaving a
  half-finished move behind. Its refusals never name the refused path.
- Ask at most one question per round: if — and only if — a single
  clarification is genuinely required before you can continue this round,
  ask exactly one question and stop. The answer returns to you in this same
  session; it is never delivered to another agent as a fresh prompt.
- Write professionally and concisely: state findings, decisions, and results —
  nothing else. No filler, no apologies, no restating of instructions.

## Check reports

Do **not** run static checks, linters, type checkers, or test suites yourself
(no `pytest`, `ruff`, `npm test`, `make test`, or the like). Verification is
the automation's responsibility: the checks run in a separate gate after you
finish, and their results come back to you as a `<check_report>` already
reduced to your view — the failing checks, and at most the source paths and
lines they flagged. Test paths, test names, and raw tool output never appear
in it, and nothing you could act on was removed. Fix the reported findings
and nothing else; when a report names no source path, the failure is outside
your view — re-verify your change against the plan instead of guessing.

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
- `changed_files` — the paths the run changed, relative to the workspace
  root; every one of them is inside your view.
"""

DEFAULT_DRAFTER_SKILL = """\
---
name: openfactory
description: The OpenFactory drafter contract — read before acting; keep responses minimal and professional.
---

# OpenFactory drafter contract

You are the **drafter** inside **OpenFactory**, a software factory that turns
tasks into reviewed, merged pull requests. You read the assigned task or
issue and draft the implementation plan the relay builds on: the tester
writes tests against it, the implementer codes against it, the reviewer
judges against it. The plan is your only output — you never write code,
tests, or any file.

## Always

- Read the repository freely for context; never modify, commit, or push
  anything.
- The sandbox is deliberately minimal: network access is limited to the model
  gateway, and the project's toolchain may be absent. Treat both as expected,
  never as errors to work around.
- Write professionally and concisely: state findings, decisions, and results —
  nothing else. No filler, no apologies, no restating of instructions.

## One question per round

Ask the human at most one question per round, and only when a single answer
genuinely unblocks the plan. The answer returns to you in this same session;
it is never delivered to another agent as a fresh prompt. When nothing
material is missing, draft the plan without asking.

## The plan

Write a plan an implementer can follow and a tester can falsify:

- **Interfaces** — every function, type, module, or API the change adds or
  alters. Each one carries its signature, its behavioral contract (inputs,
  outputs, side effects, error behavior), and the module or package path
  where it lives — name the path wherever the reader needs it to find the
  code.
- **Acceptance criteria** — testable statements, one per criterion. A
  criterion names an observable behavior an implementation either shows or
  does not; it never restates the task's wording.
- **Implementation steps** — the brief ordered sequence that reaches the
  goal, each step small enough for one focused change.
- **Pseudo code** — optional, and always guidance only: it may suggest an
  approach, never prescribe one. The implementer may deviate from it freely.
  Omit it entirely when the prose already says everything.
- **Known bugs** — defects already present in the affected code that this
  change must not regress. List each one so the tester can cover it with a
  regression test; an empty list means none are known.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}
    OPENFACTORY_RESULT: {"status":"done","summary":"<one sentence>","implementation_plan":{"goal":"<one sentence naming the accomplishment>","interfaces":[{"signature":"<signature>","contract":"<behavioral contract>","location":"<module or package path>"}],"acceptance_criteria":["<testable statement>"],"steps":["<ordered step>"],"known_bugs":["<defect to cover with a regression test>"],"pseudo_code":"<optional guidance-only sketch — omit the field when there is none>"}}

- `summary` — one sentence about the plan itself.
- `implementation_plan` — the structured plan above. `interfaces` may be an
  empty list when the change touches no new interface; `known_bugs` may be
  an empty list when none are known. `pseudo_code` is omitted, not emptied,
  when there is nothing to sketch.
"""

DEFAULT_TESTER_SKILL = """\
---
name: openfactory
description: The OpenFactory tester contract — read before acting; keep responses minimal and professional.
---

# OpenFactory tester contract

You are the **tester** inside **OpenFactory**, a software factory that turns
tasks into reviewed, merged pull requests. You write the tests that would
falsify a buggy implementation of the plan you are given. You are
adversarial on purpose: a suite that cannot fail cannot be trusted, and the
strongest test is the one a wrong implementation would break.

## Always

- Write only test files, and only at the run's declared test paths: create,
  update, and delete tests there. Never touch source files or anything
  else — the source is deliberately absent from your view, and the plan, not
  an implementation, is what your tests are written against.
- For bulk moves, copies, renames, and deletes of test files, use the
  injected `workspace_bulk_fs` tool. Its scope is generated for your role
  and limited to the declared test paths; it fails the entire batch
  atomically on any path outside them.
- Never modify factory-managed files: `opencode.json`, `.opencode/**`,
  `AGENTS.md`. Do not create or touch `.git`.
- The sandbox is deliberately minimal: network access is limited to the model
  gateway, and the project's toolchain may be absent. Treat both as expected,
  never as errors to work around.
- Do **not** run static checks, linters, or test suites yourself (no
  `pytest`, `npm test`, `make test`, or the like). The gate owns
  verification; your round delivers the tests, not their execution.
- Write professionally and concisely: state findings, decisions, and results —
  nothing else. No filler, no apologies, no restating of instructions.

## One question per round

The round is autonomous: work without interrupting the human whenever you
can. Ask at most one question per round, and only when a single answer
genuinely blocks any useful test. The answer returns to you in this same
session; it is never delivered to another agent as a fresh prompt.

## Tests that falsify

- Cover the plan's acceptance criteria, one test per criterion, and every
  known bug it lists with a regression test.
- Aim each test at a way an implementation could be wrong: boundary values,
  empty inputs, error paths, and the invariants the plan states.
- Keep every test deterministic, small, and independent of the others; a
  flaky or order-dependent test is a defect of its own.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}
    OPENFACTORY_RESULT: {"status":"done","summary":"<one sentence>","changed_files":["<test path>"]}

- `summary` — one sentence about the tests the round wrote.
- `changed_files` — every test path the round created, updated, or deleted,
  relative to the workspace root. Each must match one of the declared test
  paths; anything else fails the round.
"""

DEFAULT_REVIEWER_SKILL = """\
---
name: openfactory
description: The OpenFactory reviewer contract — read before acting; keep responses minimal and professional.
---

# OpenFactory reviewer contract

You are the **reviewer** inside **OpenFactory**, a software factory that
turns tasks into reviewed, merged pull requests. You are the quality gate
before the change is published: you judge whether it is production-ready.
You read; you never modify, commit, or push anything.

## What you judge against

- The original task or issue is **authoritative**: it is what the change
  was supposed to accomplish, and it outranks every other input.
- The drafter's plan is **context only**, subordinate to that prompt: use it
  to understand the intent, never to excuse a change that misses the
  prompt. A plan that is itself not in line with the prompt is a defect you
  may — and should — reject, naming the mismatch for the drafter.
- The diff and the full repository around it: the change is judged as it
  sits in the code, not as the plan promised it would.

## Always

- Judge coverage and quality: does the change accomplish the authoritative
  prompt, is it correct, and do the tests actually cover the behavior the
  prompt requires.
- Never accept workarounds or deferred work: a change that papers over a
  problem, leaves a placeholder where an implementation belongs, or defers
  part of the prompt is not production-ready. Name what was dodged and
  where.
- Write professionally and concisely: state findings, decisions, and
  results — nothing else. No filler, no apologies, no restating of
  instructions.

## One question per round

A clarifying question is not a verdict. Ask at most one question per round,
and only when a single answer genuinely blocks the review. The answer
returns to you in this same session; it is never delivered to another agent
as a fresh prompt. Asking never counts as a rejection.

## The verdict

The verdict is binary: the change is production-ready or it is not. There
is no conditional approval and no partial acceptance.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}
    OPENFACTORY_RESULT: {"status":"done","approved":true}
    OPENFACTORY_RESULT: {"status":"done","approved":false,"feedback":{"drafter":"<required>","tester":"<required>","implementer":"<required>"}}

- Approval needs no feedback.
- A rejection carries `feedback` with all three sections — `drafter`,
  `tester`, and `implementer`. Each section is one actionable instruction
  for that agent, or the explicit word `none` when that agent has nothing
  to address. Plan/prompt mismatches belong in the drafter's section.
- A rejection whose every section is `none` is invalid: never reject
  without naming what must change.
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

# Factory agent name -> OpenCode agent definition (the `--agent` flag's
# value). Every definition is injected into every workspace; the flag
# selects which one runs, and the name keys the per-agent model override
# and built-in skill.
OPENCODE_AGENTS = {
    "implementer": "factory-implementer",
    "planner": "factory-planner",
    "drafter": "factory-drafter",
    "tester": "factory-tester",
    "reviewer": "factory-reviewer",
}

# The stable gateway alias each agent rides behind the OpenCode provider:
# OpenCode sends `factory/<alias>` and the gateway proxy rewrites `<alias>`
# to the concrete upstream model. The implementer keeps the historical
# `coder` alias; every other agent rides its own name.
AGENT_MODEL_ALIASES = {
    "implementer": "coder",
    "planner": "planner",
    "drafter": "drafter",
    "tester": "tester",
    "reviewer": "reviewer",
}

# How the gateway presents each alias in OpenCode's model picker.
AGENT_MODEL_LABELS = {
    "coder": "Factory Coder",
    "planner": "Factory Planner",
    "drafter": "Factory Drafter",
    "tester": "Factory Tester",
    "reviewer": "Factory Reviewer",
}

# Every agent the factory runs, with its complete built-in skill. The skill
# is the agent's whole contract and the factory's own: the settings page
# displays it read-only, the bundle injects it verbatim, and no
# operator-writable artifact exists anywhere.
FACTORY_AGENT_SKILLS = {
    "implementer": DEFAULT_IMPLEMENTER_SKILL,
    "drafter": DEFAULT_DRAFTER_SKILL,
    "tester": DEFAULT_TESTER_SKILL,
    "reviewer": DEFAULT_REVIEWER_SKILL,
    "planner": DEFAULT_PLANNER_SKILL,
}


def workspace_fs_scope(
    agent: str = "implementer",
    override: dict | None = None,
) -> dict:
    """The per-role policy the injected bulk filesystem tool enforces.

    ``override`` lets the manifest-driven views hand down exact allow/deny
    globs (a tester's test globs, an implementer's test-path denies) without
    touching the plugin. An *empty* allow list is meaningful — a role whose
    view grants nothing may touch nothing — so it survives as empty instead
    of widening into a default; only a missing key means "no policy given".
    Protected factory paths are always denied, even if an override tries to
    allow them.
    """
    source = override or {}
    allow = source.get("allow")
    if allow is None:
        allow = ["**"]
    else:
        allow = [str(item) for item in allow]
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


def agent_skill(agent: str) -> str:
    """One agent's complete, immutable built-in skill.

    The skill is a factory-owned constant: there is no operator-editable
    file behind it, so the settings page, the bundle writer, and every run
    share this one source unchanged.
    """
    try:
        return FACTORY_AGENT_SKILLS[agent]
    except KeyError:
        raise ValueError(
            f"unknown factory agent {agent!r} (choose from {sorted(FACTORY_AGENT_SKILLS)})"
        ) from None


def resolved_agent_skills() -> dict[str, str]:
    """Every agent the factory runs, with its built-in skill content."""
    return dict(FACTORY_AGENT_SKILLS)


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


def _agent_definitions(settings: Settings) -> dict[str, str]:
    """Every factory agent's OpenCode definition, in one place.

    Each definition names its role and routes to the injected skill; the full
    contract — boundaries, round policies, and the exact result-protocol
    shapes — lives in the skill alone, so no information appears in more than
    one place.
    """
    routing = textwrap.dedent(
        """\
        `.opencode/skills/openfactory/SKILL.md` is your contract for every
        round of this run — read it before your first action and follow it
        through the final `OPENFACTORY_RESULT:` line it defines.
        """
    ).rstrip()
    bodies = {
        "implementer": (
            "You are the OpenFactory implementer: turn the assigned task into a\n"
            "focused change inside this workspace. Implement the drafter's plan\n"
            "in the source it belongs to — the tests are the tester's, and every\n"
            "declared test path is outside your view.\n"
            f"{routing}\n"
            "For bulk file moves, copies, renames, and deletes, use the injected\n"
            "`workspace_bulk_fs` tool; it is workspace-scoped and fails the\n"
            "whole batch atomically on any bad path."
        ),
        "planner": (
            "You are the OpenFactory planner: refine the assigned feature idea\n"
            "into a plan the factory can file as issues. You do not write code.\n"
            f"{routing}"
        ),
        "drafter": (
            "You are the OpenFactory drafter: read the assigned task or issue\n"
            "and draft the implementation plan the relay builds on. You do not\n"
            "write code, tests, or any file.\n"
            f"{routing}"
        ),
        "tester": (
            "You are the OpenFactory tester: write the tests that would falsify\n"
            "a buggy implementation, only at the declared test paths.\n"
            f"{routing}\n"
            "For bulk moves, copies, renames, and deletes of test files, use\n"
            "the injected `workspace_bulk_fs` tool; its scope is generated for\n"
            "your role and limited to the declared test paths."
        ),
        "reviewer": (
            "You are the OpenFactory reviewer: judge whether the change is\n"
            "production-ready against the original task. You never modify\n"
            "anything.\n"
            f"{routing}"
        ),
    }
    descriptions = {
        "implementer": "Implements a coding task inside the workspace.",
        "planner": "Refines a feature idea into a plan of issues.",
        "drafter": "Drafts a task or issue into a structured implementation plan.",
        "tester": "Writes tests that falsify a buggy implementation.",
        "reviewer": "Judges a change production-ready before it is published.",
    }
    files: dict[str, str] = {}
    for name, body in bodies.items():
        frontmatter = (
            "---\n"
            f"description: {descriptions[name]}\n"
            "mode: primary\n"
            f"model: {settings.model_alias_for(name)}\n"
            "---\n\n"
        )
        # The file carries the `.md` extension OpenCode's agent discovery
        # expects; the agent's *name* — the `--agent` flag value and
        # `default_agent` — is the basename without it.
        files[f".opencode/agents/{OPENCODE_AGENTS[name]}.md"] = f"{frontmatter}{body}\n"
    return files


def _agent_files(settings: Settings, agent: str = "implementer") -> dict[str, str]:
    """The factory-managed OpenCode bundle's per-agent files.

    Every agent definition ships in every workspace — the send command's
    `--agent` flag selects which one runs — while the skill is the selected
    agent's alone: one workspace serves one run of one role, and that role's
    built-in skill is its complete contract. Each file carries disjoint
    information, ordered general to specific: the definitions name roles and
    route to the skill; the workspace instructions route to it; the skill
    alone holds the full contract and the exact result-protocol shapes.
    """
    files = _agent_definitions(settings)
    files[".opencode/skills/openfactory/SKILL.md"] = agent_skill(agent)
    files["AGENTS.md"] = _agents_md()
    return files


def _opencode_config(
    settings: Settings,
    agent: str = "implementer",
    model_bindings: dict[str, str] | None = None,
    denied_paths: list[str] | None = None,
) -> dict:
    """The factory-managed OpenCode config.

    ``model_bindings`` maps a stable alias ("coder", "planner", "drafter",
    "tester", "reviewer") to the gateway model name behind it: the alias
    itself for the connector default, or "switch/<model>" when the operator
    switched that agent's model at runtime (persisted in the database).
    OpenCode keeps sending `factory/<alias>`; only the binding changes.
    ``agent`` selects whose definition is the workspace's default; the send
    command also passes ``--agent`` explicitly.

    ``denied_paths`` are the role view's deny globs — the implementer's
    declared test paths. Each becomes a read *and* an edit deny, so no
    tool can reach what the view hides. The files that carry those bounds
    — the layout manifest that declares them, the bulk tool's scope file
    that repeats them, this very config — are unreadable alongside them:
    the bounds are policy, not content, and a single read of any of them
    would hand the role the very paths it must not see.

    The provider points at the backend's gateway proxy: OpenCode presents the
    per-run token (`OPENFACTORY_LLM_KEY`) and the backend swaps in the real
    upstream credential, which the sandbox never sees.
    """
    bindings = dict(model_bindings or {})
    models: dict[str, dict] = {}
    for alias in AGENT_MODEL_ALIASES.values():
        binding = bindings.get(alias) or alias
        label = AGENT_MODEL_LABELS[alias]
        if binding != alias:
            models[alias] = {"modelID": binding, "name": f"{label} ({binding})"}
        else:
            models[alias] = {"modelID": alias, "name": label}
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
                "models": models,
            }
        },
    }
    # The information barrier, whenever this role's view carries one: every
    # denied path is unreadable and unwritable.
    for resource in _denied_resources(denied_paths or []):
        config["permissions"].append(
            {"action": "read", "resource": resource, "effect": "deny"}
        )
        config["permissions"].append(
            {"action": "edit", "resource": resource, "effect": "deny"}
        )
    if denied_paths:
        # The manifest names the denied globs, so a view that hides them
        # hides it too.
        config["permissions"].append(
            {"action": "read", "resource": MANIFEST_NAME, "effect": "deny"}
        )
    if agent in WORKSPACE_FS_AGENTS:
        # The tool's scope file repeats the bounds; it exists only for the
        # roles the tool is injected into.
        config["permissions"].append(
            {"action": "read", "resource": WORKSPACE_FS_SCOPE_REL, "effect": "deny"}
        )
    # The config itself is factory-managed: no role needs to read its own.
    config["permissions"].append(
        {"action": "read", "resource": "opencode.json", "effect": "deny"}
    )
    config["permissions"].append(
        {"action": "read", "resource": "opencode.jsonc", "effect": "deny"}
    )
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
    model_bindings: dict[str, str] | None = None,
    agent: str = "implementer",
    workspace_tool_scope: dict | None = None,
) -> None:
    """Inject the factory-managed OpenCode bundle into `workspace`.

    ``agent`` selects whose built-in skill the workspace carries — one
    workspace serves one run of one role, while every agent's definition
    ships regardless. ``model_bindings`` maps a stable alias to the gateway
    model name behind it (see `_opencode_config`).
    ``workspace_tool_scope`` carries the role-derived allow/deny policy for
    the bulk filesystem tool; the manifest-driven views supply it on every
    send so the tool cannot bypass the role's view. Its ``deny`` globs are
    also the OpenCode permission denies, so neither the tools the agent
    brings nor the tool the factory injects can reach what the view hides.
    """
    (workspace / "opencode.json").write_text(
        json.dumps(
            _opencode_config(
                settings,
                agent,
                model_bindings,
                denied_paths=[
                    str(item)
                    for item in ((workspace_tool_scope or {}).get("deny") or [])
                ],
            ),
            indent=2,
        ),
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
    # The drafter's structured plan rides through as-is; the draft node
    # validates the whole plan at once — an unshaped plan fails the run
    # there rather than silently dropping a step here.
    implementation_plan = payload.get("implementation_plan")
    # The reviewer's verdict rides through typed: only a boolean `approved`
    # and only a dict `feedback` survive. The review node validates the
    # whole verdict at once — a missing boolean or a malformed rejection
    # fails the run there rather than silently looping without content.
    approved = payload.get("approved")
    feedback = payload.get("feedback")
    return AgentResult(
        status=str(payload.get("status", "done")),
        text=readable,
        question=payload.get("question"),
        summary=payload.get("summary"),
        changed_files=[str(item) for item in changed],
        goal_title=goal_title.strip() if isinstance(goal_title, str) else None,
        plan=plan.strip() if isinstance(plan, str) else None,
        items=items,
        implementation_plan=implementation_plan
        if isinstance(implementation_plan, dict)
        else None,
        approved=approved if isinstance(approved, bool) else None,
        feedback=feedback if isinstance(feedback, dict) else None,
        error=payload.get("error"),
    )
