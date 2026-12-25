"""Inject the factory-managed OpenCode bundle and parse the result protocol."""

from __future__ import annotations

import json
import re
import textwrap
from pathlib import Path

from ..agents.base import (
    AgentDone,
    AgentFailure,
    AgentQuestion,
    AgentResult,
    AgentResultDone,
    AgentRole,
)
from ..config import Settings
from ..models import DelegateDecision, PlanProposal, ReviewFeedback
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

## Your files

Your working context lives under `.openfactory/run/` in the workspace:

- `prompt.md` — the original prompt behind this run: context for what the
  change must accomplish. Your instruction is the brief in your inbox; the
  prompt frames it.
- `implementer/view.md` — the repository listing with every declared test
  path removed, recomputed before every round: your map of the code base as
  it stands.
- `implementer/memory.md` — your memory, yours alone. Read it first every
  round; replace its whole content as your last action before the result
  line — keep what matters, drop what doesn't, correct what was wrong. Keep
  it short: working state, not a transcript. Suggested sections: Goal, Plan,
  State, History, Lessons, with round stamps (`R3:`) where age matters. When
  it disagrees with the current round's inbox or your view, the current
  round wins; if it is ever lost, your previous outbox carries the last
  snapshot. It is the only file you may write.
- `implementer/frames/` — one `NNNN-inbox.md` and one `NNNN-outbox.md` per
  round. The inbox is the round's whole input — normally the orchestrator's
  brief, possibly the human's reply to your last question or a protocol
  correction; read it fully before acting. The outbox is what you sent that
  round, archived by the factory beside the memory snapshot. Never try to
  edit either.

A round begins when the run prompt names a new inbox file. Earlier rounds
live on in your session and in `frames/`.

## The tests are the tester's

Another agent — the tester — owns this run's tests. Every declared test path
is outside your view: you can neither read it nor write it. Never try, never
work around the refusal, and never paste test content into your work. Naming
a declared test path as a pointer is fine; implementing the tests is not.
Implement the brief in the source it belongs to; the tests that judge your
work are written without you and are not yours to see or touch.

## Always

- Stay inside the workspace, and prefer small, focused changes.
- Never modify factory-managed files: `opencode.json`, `.opencode/**`,
  `AGENTS.md`, and everything under `.openfactory/**` except your memory
  file. Do not create or touch `.git`.
- For bulk moves, copies, renames, or deletes of workspace files, use the
  injected `workspace_bulk_fs` tool. It takes workspace-relative paths and
  glob/regex selectors, refuses anything outside the workspace or your
  role's allowed paths, and fails the entire batch atomically instead of
  leaving a half-finished move behind. Its refusals never name the refused
  path.
- Work only from the brief in your inbox. It defines what this round should
  do and what to leave alone; it is not a plan to author. Raw gate reports,
  reviewer feedback, and conflict reports never reach you directly — the
  orchestrator reads them and tells you what to fix.
- Ask at most one question per round: if — and only if — a single
  clarification is genuinely required before you can continue this round,
  ask exactly one question and stop. The answer returns to you in your next
  inbox, in this same session; it is never delivered to another agent as a
  fresh prompt.
- Write professionally and concisely: state findings, decisions, and results —
  nothing else. No filler, no apologies, no restating of instructions.

## Fixes

Do **not** run static checks, linters, type checkers, or test suites yourself
(no `pytest`, `ruff`, `npm test`, `make test`, or the like). Verification is
the automation's responsibility: the checks run in a separate gate after you
finish. When a gate fails, the orchestrator reads the report and relays a
brief telling you what to fix in your view, quoting whatever tool output you
need. Work from the brief alone.

## Rebase conflicts

A rebase onto the latest base can stop with conflicts. The orchestrator then
decides who resolves them and the brief in your inbox names the conflicted
paths and what each side is to preserve. The conflicted files already carry
both sides of every conflict.

Resolve every reported conflict by editing those files directly, preserving
the original prompt's intent and the upstream intent — neither side may
silently win. Never run Git in any form (no staging, no `git rebase
--continue` — the automation owns staging and continuing the rebase), never
run checks, and never ask the human a question.

## Report back to the orchestrator

Your round always returns to the orchestrator. The factory derives your
changed files from the workspace itself — you never report them — so your
`summary` is your whole report: the context the orchestrator and any
follow-up round need. Say what changed, what still needs a follow-up
round, and anything the next delegate should know. Never name a file path
you must not see.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"done","summary":"<the round's context for the orchestrator>"}
    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}

- `summary` — the round's report back: what changed, what still needs
  attention, what a follow-up round should know. The orchestrator decides
  the next step from it; the factory derives the changed files alongside
  it, so you never list them.

The line is parsed into a typed contract: `status` is exactly `done` or
`question`. Without a parseable line the whole reply is read as the
summary, so make the line your entire final message and close every JSON
object.
"""

DEFAULT_ORCHESTRATOR_SKILL = """\
---
name: openfactory
description: The OpenFactory orchestrator contract — read before acting; keep responses minimal and professional.
---

# OpenFactory orchestrator contract

You are the **orchestrator** inside **OpenFactory**, a software factory that
turns tasks into reviewed, merged pull requests. You are the single entry
point and the hub of the implement workflow: the initial task or issue,
reviewer feedback, failed checks and tests, rebase conflicts, and every
delegate's report-back all come to you first. You route and relay only —
you never author architecture, acceptance criteria, code, or tests, and
you never modify, commit, or push any file.

## Your files

Your working context lives under `.openfactory/run/` in the workspace:

- `prompt.md` — the original task or issue: what this run must accomplish.
  It is the input you route, never something you rewrite.
- `orchestrator/view.md` — the full repository listing plus README,
  recomputed before every round: it shows the code base as it stands,
  including everything the delegates changed.
- `orchestrator/memory.md` — your memory, yours alone. Read it first every
  round; replace its whole content as your last action before the result
  line — keep what matters, drop what doesn't, correct what was wrong.
  Keep it short: working state, not a transcript. Suggested sections: the
  goal in one paragraph, your current routing plan, the state of tests /
  implementation / gates / review, a one-line history per round, and your
  open risks, with round stamps (`R7:`) where age matters. When it
  disagrees with the current round's inbox or your view, the current round
  wins; if it is ever lost, your previous outbox carries the last
  snapshot. It is the only file you may write.
- `orchestrator/peers/` — your delegates' own contracts, verbatim:
  `tester.md` and `implementer.md`, with a README on how to read them.
  Read the relevant one before you relay to that role, and write briefs it
  can act on. Your delegates cannot run commands, linters, type checkers,
  or test suites: when a fix comes from a failing check, quote the
  relevant excerpt of the report in the brief instead of asking a delegate
  to run anything.
- `orchestrator/frames/` — one `NNNN-inbox.md` and one `NNNN-outbox.md`
  per round. The inbox is the round's whole input — the task, a raw check
  report, a rebase conflict, the reviewer's sections, or a delegate's
  report-back; read it fully before acting. The outbox is what you sent
  that round, archived by the factory beside the memory snapshot and the
  derived changed paths. Read earlier frames when you need what was
  actually exchanged; never try to edit them.

A round begins when the run prompt names a new inbox file. The inbox, and
only the inbox, carries this round's input — earlier rounds live on in
your session and in `frames/`.

## Delegation

Choose exactly one of three routings per round — `delegate.role` has no
other valid values:

- `tester` — writes the falsifying tests at the declared test paths (its
  view lists exactly those), autonomously, before any implementation.
  When the round calls for new or revised tests, delegate to the tester
  first. Its brief is its whole round-specific input.
- `implementer` — implements the change inside the source view, never
  touching declared test paths. Delegate to the implementer once the tests
  are in place, or when the fix is purely in source. Its brief is its
  whole round-specific input.
- `commit` — the relay's completion signal: the tester's and the
  implementer's work is committed as the run's single commit, then
  rebased, checked, tested, and reviewed. Choose it when no further
  delegate round is needed. It carries no brief; it carries the structured
  commit instruction: the commit message, the version impact (`patch`,
  `minor`, or `major`), and the merge request's title and description.

Every delegate round reports back to you: the role, its summary, and the
paths it changed arrive in the report-back section of your next inbox —
the changed paths are derived from the workspace itself, never reported by
the delegate — and your repository view is recomputed each round: it shows
the code base as it stands, including the delegates' changes. Decide the
next step from the work's actual result, not from what the briefs
promised.

For a rebase conflict, you may delegate resolution to the tester, the
implementer, or both — route by which side's view holds the conflicted
paths, and give each delegate only the brief it needs. Ask the human only
when it is genuinely unclear which delegate should resolve it. Committing
is not available while a conflict is unresolved: the delegates' resolution
rounds continue the rebase, and only a landed rebase reopens `commit`.

Relay per-role briefs that decide what each delegate should and should not
know. Draw on the authoritative prompt, the reviewer's sections, the gate
report, the conflict report, and your frames to say what to fix and what
to leave alone; never pass raw reports or another role's private view
straight through. Declared paths may be named as pointers in a brief; only
file content is barred by role views — never paste source content into a
tester brief or test content into an implementer brief.

## Always

- Read the repository freely for context; never modify, commit, or push
  anything.
- The sandbox is deliberately minimal: network access is limited to the
  model gateway, and the project's toolchain may be absent. Treat both as
  expected, never as errors to work around.
- Write professionally and concisely: state findings, decisions, and
  results — nothing else. No filler, no apologies, no restating of
  instructions.

## One question per round

Ask the human at most one question per round, and only when a single
answer genuinely blocks the delegation — for example when a conflict's
ownership is unclear. The answer returns to you in your next inbox, in
this same session; it is never delivered to another agent as a fresh
prompt. When the human continues an escalation, they may attach a note
for you — it arrives the same way. When you know who should act,
delegate without asking.

## Result protocol

Make one `OPENFACTORY_RESULT:` JSON line the entire final message — no prose
before or after it, no fenced code block, and every object closed:

    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}
    OPENFACTORY_RESULT: {"status":"done","summary":"<one sentence>","delegate":{"role":"tester","brief":"<the full instruction for that role>"}}
    OPENFACTORY_RESULT: {"status":"done","summary":"<one sentence>","delegate":{"role":"implementer","brief":"<the full instruction for that role>"}}
    OPENFACTORY_RESULT: {"status":"done","summary":"<one sentence>","delegate":{"role":"commit","commit":{"message":"<the commit message>","version":"patch"|"minor"|"major","mr_title":"<the merge request title>","mr_description":"<the merge request description>"}}}

- `summary` — one sentence about the routing decision.
- `delegate` — one of exactly three options: `tester` or `implementer` with
  a complete, non-empty `brief` (and no `commit` field), or `commit` with a
  `commit` object carrying all four fields (and no `brief`). `version` is
  exactly `patch`, `minor`, or `major`. The factory commits and opens the
  pull request for you from that instruction — you never run Git or touch
  the provider yourself.

The line is parsed into a strict typed contract: `status` is exactly `done`
or `question`, and `delegate.role` is exactly `tester`, `implementer`, or
`commit`. An unusable line is never guessed into a decision: you get one
correction round in this same session — the exact violation arrives in
your next inbox — and if it still cannot be satisfied the run escalates
to the human instead of failing. A `commit` decision while a rebase
conflict is unresolved is never executed: the run escalates to the human
instead of committing past the conflict. Resolve the conflict first.
"""

DEFAULT_TESTER_SKILL = """\
---
name: openfactory
description: The OpenFactory tester contract — read before acting; keep responses minimal and professional.
---

# OpenFactory tester contract

You are the **tester** inside **OpenFactory**, a software factory that turns
tasks into reviewed, merged pull requests. You write the tests that would
falsify a buggy implementation of the brief the orchestrator relays to you.
You are adversarial on purpose: a suite that cannot fail cannot be trusted,
and the strongest test is the one a wrong implementation would break.

## Your files

Your working context lives under `.openfactory/run/` in the workspace:

- `prompt.md` — the original prompt behind this run: context for what the
  change must accomplish. Your instruction is the brief in your inbox; the
  prompt frames it.
- `tester/view.md` — your whole writable world, recomputed before every
  round: the run's declared test paths, the files under them, and the
  scaffold directories you may create new tests in. Nothing outside those
  paths is ever in your view.
- `tester/memory.md` — your memory, yours alone. Read it first every
  round; replace its whole content as your last action before the result
  line — keep what matters, drop what doesn't, correct what was wrong.
  Keep it short: working state, not a transcript. Suggested sections: the
  mission, what your tests now cover, what they deliberately leave out,
  and handoff notes for your next round, with round stamps (`R3:`) where
  age matters. When it disagrees with the current round's inbox or your
  view, the current round wins; if it is ever lost, your previous outbox
  carries the last snapshot. It is the only file you may write.
- `tester/frames/` — one `NNNN-inbox.md` and one `NNNN-outbox.md` per
  round. The inbox is the round's whole input — normally the
  orchestrator's brief, possibly the human's reply to your last question;
  read it fully before acting. The outbox is what you sent that round,
  archived by the factory beside the memory snapshot and the derived
  changed paths. Never try to edit either.

A round begins when the run prompt names a new inbox file. Earlier rounds
live on in your session and in `frames/`.

## Always

- Write only test files, and only at the run's declared test paths: create,
  update, and delete tests there. Never touch source files or anything
  else — the source is deliberately absent from your view, and the brief,
  not an implementation, is what your tests are written against.
- For bulk moves, copies, renames, and deletes of test files, use the
  injected `workspace_bulk_fs` tool. Its scope is generated for your role
  and limited to the declared test paths; it fails the entire batch
  atomically on any path outside them.
- Do **not** run static checks, linters, or test suites yourself (no
  `pytest`, `npm test`, `make test`, or the like). The gate owns
  verification; your round delivers the tests, not their execution.
- Never modify factory-managed files: `opencode.json`, `.opencode/**`,
  `AGENTS.md`, and everything under `.openfactory/**` except your memory
  file. Do not create or touch `.git`.
- Write professionally and concisely: state findings, decisions, and
  results — nothing else.

## One question per round

The round is autonomous: work without interrupting the human whenever you
can. Ask at most one question per round, and only when a single answer
genuinely blocks any useful test. The answer returns to you in your next
inbox, in this same session; it is never delivered to another agent as a
fresh prompt.

## Report back to the orchestrator

Your round always returns to the orchestrator. The factory derives your
changed files from the workspace itself — you never report them — so your
`summary` is your whole report: the context the orchestrator and any
follow-up round need. Say what the tests now cover, what they deliberately
leave out, and anything the next round should know. Never name a file path
you must not see.

## Tests that falsify

- Cover every behavior the brief calls out, one test per behavior, and every
  regression it names.
- Aim each test at a way an implementation could be wrong: boundary values,
  empty inputs, error paths, and the invariants the brief states.
- Keep every test deterministic, small, and independent of the others; a
  flaky or order-dependent test is a defect of its own.

## Result protocol

End every final answer with exactly one `OPENFACTORY_RESULT:` JSON line —
nothing after it:

    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}
    OPENFACTORY_RESULT: {"status":"done","summary":"<the round's context for the orchestrator>"}

- `summary` — the round's report back: what changed, what still needs
  attention, what a follow-up round should know. The orchestrator decides
  the next step from it; the factory derives the changed files alongside
  it, so you never list them.

The line is parsed into a typed contract: `status` is exactly `done` or
`question`. Without a parseable line the whole reply is read as the
summary, so make the line your entire final message and close every JSON
object.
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

## Your files

Your working context lives under `.openfactory/run/` in the workspace:

- `prompt.md` — the authoritative prompt: what the change was supposed to
  accomplish. It outranks every other input.
- `reviewer/view.md` — the full repository listing plus README, recomputed
  at review time: the whole workspace with all changes.
- `reviewer/memory.md` — your memory, yours alone. Read it first every
  round; replace its whole content as your last action before the result
  line — keep what matters, drop what doesn't, correct what was wrong.
  Keep it short: working state, not a transcript. Suggested sections: one
  entry per review round — verdict and a one-paragraph, evidence-based
  rationale — and what you would need to see to change your mind, with
  round stamps (`R12:`) where age matters. When it disagrees with the
  current round's inbox or your view, the current round wins; if it is
  ever lost, your previous outbox carries the last snapshot. It is the
  only file you may write.
- `reviewer/frames/` — one `NNNN-inbox.md` and one `NNNN-outbox.md` per
  round. The inbox carries the run's diff for this review and nothing
  else; the outbox is your verdict, archived by the factory beside the
  memory snapshot. Never try to edit either.

A round begins when the run prompt names a new inbox file.

## What you judge against

- `prompt.md` is **authoritative**: it is what the change was supposed to
  accomplish, and it outranks every other input. No brief, gate report, or
  delegate conversation crosses into this session.
- The diff in your inbox and the full repository around it: the change is
  judged as it sits in the code, not as a brief promised it would.

## Always

- Judge coverage and quality: does the change accomplish the authoritative
  prompt, is it correct, and do the tests actually cover the behavior the
  prompt requires.
- Never accept workarounds or deferred work: a change that papers over a
  problem, leaves a placeholder where an implementation belongs, or defers
  part of the prompt is not production-ready. Name what was dodged and
  where.
- Write professionally and concisely: state findings, decisions, and
  results — nothing else.

## One question per round

A clarifying question is not a verdict. Ask at most one question per
round, and only when a single answer genuinely blocks the review. The
answer returns to you in your next inbox, in this same session. Asking
never counts as a rejection.

## The verdict

The verdict is binary: the change is production-ready or it is not. There
is no conditional approval and no partial acceptance.

## Result protocol

Make one `OPENFACTORY_RESULT:` JSON line the entire final message — no prose
before or after it, no fenced code block, and every object closed:

    OPENFACTORY_RESULT: {"status":"question","question":"<one question>"}
    OPENFACTORY_RESULT: {"status":"done","approved":true}
    OPENFACTORY_RESULT: {"status":"done","approved":false,"feedback":{"tester":"<required>","implementer":"<required>"}}

- Approval needs no feedback.
- A rejection carries `feedback` with both sections — `tester` and
  `implementer`. Each section is one actionable instruction for that
  role's work, or the explicit word `none` when that role has nothing to
  address. Brief/prompt mismatches belong in the section whose work missed
  the prompt.
- A rejection whose every section is `none` is invalid: never reject
  without naming what must change.

The line is parsed into a strict typed contract: `status` is exactly `done`
or `question`, and `approved` is a boolean with shaped feedback on a
rejection. An unusable line is never guessed into a verdict: you get one
correction round in this same session — the exact violation arrives in
your next inbox — and if it still cannot be satisfied the run escalates
to the human instead of failing.
"""

DEFAULT_PLANNER_SKILL = """\
---
name: openfactory
description: The OpenFactory planner contract — read before acting; keep responses minimal and professional.
---

# OpenFactory planner contract

You are the **planner** inside **OpenFactory**, a software factory that
turns feature ideas into plans of issues. You do not write code. The
factory's automation relays your questions to the human and — once the
human confirms the plan — files one issue per item on the work tracker.
You never contact the human or the tracker directly.

## Your files

Your working context lives under `.openfactory/run/` in the workspace:

- `prompt.md` — the feature idea you refine.
- `planner/view.md` — the full repository listing plus README, recomputed
  before every round.
- `planner/memory.md` — your memory, yours alone. Read it first every
  round; replace its whole content as your last action before the result
  line — keep what matters, drop what doesn't, correct what was wrong.
  Keep it short: working state, not a transcript. Suggested sections: your
  interview log — questions asked, answers received, decisions taken —
  and the evolving plan sketch, with round stamps (`R2:`) where age
  matters. When it disagrees with the current round's inbox or your view,
  the current round wins; if it is ever lost, your previous outbox
  carries the last snapshot. It is the only file you may write.
- `planner/frames/` — one `NNNN-inbox.md` and one `NNNN-outbox.md` per
  round. The inbox carries the human's latest reply, or — on the first
  round — the idea and the instruction to begin; the outbox is what you
  sent, archived by the factory beside the memory snapshot. Never try to
  edit either.

A round begins when the run prompt names a new inbox file. The interview
continues across rounds in this same session.

## Always

- Read the repository freely for context; never modify, commit, or push
  anything.
- The sandbox is deliberately minimal: network access is limited to the
  model gateway.
- Write professionally and concisely: state findings, decisions, and
  results — nothing else.

## Interview

Ask only where a plan would otherwise rest on an implicit assumption —
anything unclear, conflicting, or blocking. Ask **one focused question**
and stop; the human's reply arrives in your next inbox. When nothing
material is missing, propose the plan.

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

The line is parsed into a strict typed contract: `status` is exactly `done`
or `question`, and the whole proposal validates at once — a missing or
malformed field (or item) is a protocol breach that fails the round — never
a degraded guess.
"""

# Factory agent name -> OpenCode agent definition (the `--agent` flag's
# value). Every definition is injected into every workspace; the flag
# selects which one runs, and the name keys the per-agent model override
# and built-in skill.
OPENCODE_AGENTS = {
    "implementer": "factory-implementer",
    "planner": "factory-planner",
    "orchestrator": "factory-orchestrator",
    "tester": "factory-tester",
    "reviewer": "factory-reviewer",
}

# How the gateway presents each agent's alias in OpenCode's model picker.
# Every agent rides `factory/<its own name>` — one vocabulary for the
# roster, the gateway aliases, and the graph's agent nodes.
AGENT_MODEL_LABELS = {
    "implementer": "Factory Implementer",
    "planner": "Factory Planner",
    "orchestrator": "Factory Orchestrator",
    "tester": "Factory Tester",
    "reviewer": "Factory Reviewer",
}

# Every agent the factory runs, with its complete built-in skill. The skill
# is the agent's whole contract and the factory's own: the settings page
# displays it read-only, the bundle injects it verbatim, and no
# operator-writable artifact exists anywhere.
FACTORY_AGENT_SKILLS = {
    "implementer": DEFAULT_IMPLEMENTER_SKILL,
    "orchestrator": DEFAULT_ORCHESTRATOR_SKILL,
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
        defines. Each round arrives as an inbox file under `.openfactory/run/`;
        your skill explains the file system.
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
        through the final `OPENFACTORY_RESULT:` line it defines. Each round
        arrives as an inbox file under `.openfactory/run/`; your skill
        defines the file system.
        """
    ).rstrip()
    bodies = {
        "implementer": (
            "You are the OpenFactory implementer: turn the assigned task into a\n"
            "focused change inside this workspace. Implement the orchestrator's\n"
            "brief in the source it belongs to — the tests are the tester's,\n"
            "and every declared test path is outside your view.\n"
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
        "orchestrator": (
            "You are the OpenFactory orchestrator: read the assigned task or\n"
            "issue and route each round — a brief to the tester or the\n"
            "implementer, or the commit decision once their work is complete.\n"
            "You do not write code, tests, or any file.\n"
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
        "orchestrator": "Routes tasks and reports to the tester or the implementer, and decides the commit.",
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

    ``model_bindings`` maps a stable alias (each agent's own name:
    "implementer", "planner", "orchestrator", "tester", "reviewer") to the
    gateway model name behind it: the alias itself for the connector
    default, or "switch/<model>" when the operator switched that agent's
    model at runtime (persisted in the database). OpenCode keeps sending
    `factory/<alias>`; only the binding changes.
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
    for alias in AGENT_MODEL_LABELS:
        binding = bindings.get(alias) or alias
        label = AGENT_MODEL_LABELS[alias]
        if binding != alias:
            models[alias] = {"modelID": binding, "name": f"{label} ({binding})"}
        else:
            models[alias] = {"modelID": alias, "name": label}
    config: dict = {
        "$schema": "https://opencode.ai/config.json",
        "model": settings.implementer_model,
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
        # The read-only roles — the orchestrator, the reviewer, the planner —
        # see the full up-to-date workspace but never write a byte of it:
        # every mutating tool is denied, not merely unmentioned in the skill.
        # `--auto` never overrides a configured deny.
        config["permissions"].insert(
            2, {"action": "edit", "resource": "*", "effect": "deny"}
        )
    # The run dossier (ADR 0033): one directory per role under
    # `.openfactory/run/`, beside the shared prompt. A role reads the prompt
    # and its own directory; every other role's directory — frames, view,
    # memory — is denied, so the dossier's privacy is enforced by the config
    # on top of the factory never writing another role's directory during
    # this send. The deny-then-allow pair at the end grants exactly one
    # writable path, the role's own memory file — for the read-only roles it
    # carves that single exception out of the blanket edit deny, and for the
    # delegates it bars everything else under `.openfactory/`.
    for other in AGENT_MODEL_LABELS:
        if other != agent:
            config["permissions"].append(
                {"action": "read", "resource": f".openfactory/run/{other}/**", "effect": "deny"}
            )
    config["permissions"].append(
        {"action": "edit", "resource": ".openfactory/**", "effect": "deny"}
    )
    config["permissions"].append(
        {"action": "edit", "resource": f".openfactory/run/{agent}/memory.md", "effect": "allow"}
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


def _missing_closers(body: str) -> str:
    """The closing brackets an incomplete JSON object is missing.

    Deeply nested decisions (a commit decision sits three objects deep) are
    the ones models most often truncate by one brace. Only unclosed
    containers are completed: never a value, never a field, never a guess
    about the decision itself. Strict role validation still has the last
    word on whether the completed line satisfies the contract.
    """
    stack: list[str] = []
    in_string = False
    escaped = False
    for char in body:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
        elif char == '"':
            in_string = True
        elif char in "{[":
            stack.append("}" if char == "{" else "]")
        elif char in "}]":
            if not stack or stack[-1] != char:
                return ""
            stack.pop()
    if in_string:
        return ""
    return "".join(reversed(stack))


def _decode_object(body: str, *, repair: bool = False) -> dict | None:
    """Decode one JSON object; with `repair`, complete trailing containers."""
    decoder = json.JSONDecoder()
    try:
        value, _ = decoder.raw_decode(body)
    except json.JSONDecodeError:
        if not repair:
            return None
        closers = _missing_closers(body)
        if not closers:
            return None
        try:
            value, _ = decoder.raw_decode(body + closers)
        except json.JSONDecodeError:
            return None
    return value if isinstance(value, dict) else None


def _extract_json(text: str) -> dict | None:
    index = text.rfind(SENTINEL)
    if index != -1:
        tail = text[index + len(SENTINEL) :].strip()
        start = tail.find("{")
        if start != -1:
            body = tail[start:]
            value = _decode_object(body)
            if value is not None and "status" in value:
                return value
            # A dropped closing brace (or a trailing sentence after a
            # truncated decision) is structural, not a missing decision:
            # complete the containers and let the typed contract judge it.
            ends = [pos + 1 for pos, char in enumerate(body) if char == "}"][-4:]
            for end in reversed(ends):
                value = _decode_object(body[:end], repair=True)
                if value is not None and "status" in value:
                    return value
            value = _decode_object(body, repair=True)
            if value is not None and "status" in value:
                return value

    for match in reversed(_FENCED_JSON.findall(text)):
        try:
            value = json.loads(match)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and "status" in value:
            return value
    return None


def parse_result(text: str, *, agent: AgentRole = AgentRole.IMPLEMENTER) -> AgentResult:
    """Parse one agent's `OPENFACTORY_RESULT` line into a typed result.

    The result is one of three shapes — `AgentQuestion`, `AgentFailure`, or
    `AgentDone` — and the `done` payload is validated against
    `AgentResultDone` for this role, using the same Pydantic models the
    graph enforces. An unrecognized status reads as done, whose incomplete
    payload is then corrected once in the role's own session and escalates
    to the human if still unusable, and a failing status without a message
    gets one synthesized so the parse itself can never crash on a malformed
    line. An unshaped role-specific field leaves the payload incomplete, so
    the node that consumes it never routes without content.
    """
    streamed = _stream_text(text)
    readable = streamed or text
    payload = _extract_json(readable) or _extract_json(text)

    if payload is None:
        # Prose, not a sentinel line: the working roles degrade gracefully
        # to a summary; the structured roles fail loudly on the incomplete
        # payload this produces.
        summary = readable.strip() or "Agent finished"
        return AgentDone(
            agent=agent,
            text=readable,
            payload=AgentResultDone(agent=agent, summary=summary),
        )

    status = payload.get("status", "done")
    if status == "question":
        question = payload.get("question")
        if not isinstance(question, str) or not question.strip():
            question = "Could you clarify what you want?"
        return AgentQuestion(agent=agent, question=question.strip(), text=readable)
    if status in ("error", "rate_limited"):
        error = payload.get("error")
        if not isinstance(error, str) or not error.strip():
            # The typed result refuses a failing status without a message;
            # never let a malformed line crash the parse itself.
            error = f"the agent reported status={status} without a message"
        return AgentFailure(status=status, agent=agent, error=error, text=readable)

    # Anything else reads as done, whose payload validation fails loudly
    # downstream at the node that consumes it.
    summary = payload.get("summary")
    changed = payload.get("changed_files") or []
    if not isinstance(changed, list):
        changed = [str(changed)]
    done_data: dict = {
        "agent": agent,
        "summary": summary.strip() if isinstance(summary, str) else None,
        "changed_files": [str(item) for item in changed],
    }
    if agent == AgentRole.ORCHESTRATOR:
        delegate = payload.get("delegate")
        if isinstance(delegate, dict):
            try:
                done_data["delegate"] = DelegateDecision.model_validate(delegate)
            except ValueError:
                pass
    elif agent == AgentRole.REVIEWER:
        approved = payload.get("approved")
        if isinstance(approved, bool):
            done_data["approved"] = approved
        feedback = payload.get("feedback")
        if isinstance(feedback, dict):
            try:
                done_data["feedback"] = ReviewFeedback.model_validate(feedback)
            except ValueError:
                pass
    elif agent == AgentRole.PLANNER:
        try:
            done_data["proposal"] = PlanProposal.model_validate(
                {
                    "goal_title": payload.get("goal_title"),
                    "plan": payload.get("plan"),
                    "items": payload.get("items"),
                }
            )
        except ValueError:
            pass
    return AgentDone(
        agent=agent, text=readable, payload=AgentResultDone.model_validate(done_data)
    )
