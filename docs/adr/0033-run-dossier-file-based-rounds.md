# ADR 0033 — The run dossier: rounds as files, constant-size prompts

- Status: Accepted
- Date: 2026-12-25
- Superseded in part by: ADR 0050 (every step leaves its result)
- Superseded in part by: ADR 0049 (agents hand in messages through tools)
- Amended by: ADR 0040 (the implementation reviewer sees the human's answers)
- Amends: ADR 0028 (per-agent views, sessions, and clarify routing), ADR 0031 (hub-and-spoke relay), ADR 0032 (closed decision protocol and correction round)

## Context

A production run failed repeatedly with `[Errno 7] Argument list too long`
from the reviewer. The prompt is the final argv element of the sandboxed
`opencode run` invocation, and Linux `execve` caps a single argument at
128 KiB — through two exec layers (the backend spawning the Docker CLI, the
daemon execing the container entrypoint). The reviewer is the one role
whose input is unbounded: it receives the run's full diff, so any large
change (a lockfile, generated code) kills the run before the agent starts.
The failure was not even typed: the `OSError` escapes the sandbox wrapper,
which catches only `AgentRuntimeError` and `SandboxError`.

Prompts were also the wrong channel for a second reason: every round's
content was re-rendered into the conversation, so nothing an agent had
received or sent survived as an inspectable artifact, and the orchestrator
had no way to look back at what a round actually exchanged.

## Decision

Every run gets a factory-managed **dossier** under `.openfactory/run/`
inside the workspace. All round content travels as files; the argv prompt
is constant boilerplate. The `OPENFACTORY_RESULT:` line stays the decision
protocol, unchanged.

- **The argv prompt never grows.** It names exactly one file:
  `Round <n>. Read .openfactory/run/<role>/frames/<NNNN>-inbox.md and act
  on it. Make the OPENFACTORY_RESULT line your entire final message.`
  No payload can ever hit the exec argument limit again.
- **`prompt.md` is every role's context.** The original task or issue
  text, readable by all five roles. A delegate's instruction is always
  its brief; the prompt frames it. This is a deliberate widening: today
  delegates never see the task text. Only path *pointers* are governed;
  file content remains gated by the role views.
- **Per-role directories.** `<role>/view.md` (the role-projected
  repository listing, recomputed from the live workspace before every
  send), `<role>/memory.md`, and `<role>/frames/`.
- **Frames.** One `<NNNN>-inbox.md` (written by the factory before the
  send — the round's whole input: task, brief, check report, rebase
  conflict, review sections, delegate report-back, diff, the human's
  reply, or a protocol correction) and one `<NNNN>-outbox.md` (written by
  the factory after the send from the parsed result: the canonical result
  line, the delivery target, the post-round memory snapshot, and —
  appended by the graph where it derives them — the round's changed
  paths). The round number in the filename and header is the only
  ordering mark: **no timestamps**. Frames are immutable; they are the
  agent's look-back and the run's audit trail. The caller's outbox is the
  source of the callee's inbox.
- **Round numbers count frames on disk.** The next round is one past the
  role's highest inbox file — no graph bookkeeping, no collisions across
  correction and clarification rounds, checkpoint-safe by construction.
- **Memory is per run, fully replaced each round.** One file per role,
  seeded by the factory with a skeleton (Goal / Plan / State / History /
  Lessons), rewritten wholesale by the agent every round: keep what
  matters, drop what doesn't, correct what was wrong, date entries where
  age matters (`R7:`). Strictly role-private; the only file an agent may
  write. Recovery is structural: each outbox archives the post-round
  snapshot, so a destructive rewrite is rebuildable from the previous
  frame. The reset between runs is structural too — every run starts from
  a fresh clone, so nothing crosses runs.
- **Peers for the hub only.** `orchestrator/peers/` carries the tester's
  and the implementer's own skills, verbatim, generated from the same
  constants the bundle injects — the hub reads one before relaying to
  that role, and its delegates cannot run commands, linters, or suites,
  so a fix brief quotes the relevant report excerpt instead of asking a
  delegate to run anything. The **reviewer is a black box in both
  directions**: nothing about how it judges crosses out (its skill is not
  among the peers), just as nothing crosses into its session today — the
  orchestrator must route on the feedback sections, never on the rubric.
- **Corrections ride the inbox in factory voice (amends ADR 0032).** The
  protocol-correction notice becomes an `AgentSend.correction` section of
  the next inbox — never the human's reply section — while a human note
  riding the answer keeps its own section beside it. The original round's
  input follows the correction, as before.
- **Privacy is enforced twice.** The factory writes only the acting
  role's directory during a send, and the generated OpenCode config
  read-denies every foreign role's directory while allowing `edit` on
  exactly the own `memory.md` (ordered rules, last-match-wins). Memory
  cannot smuggle content across views: a writer never had the barred
  content.
- **The dossier never reaches git.** `.openfactory/` joins the repository
  exclude (`_EXCLUDE_LINES`), so `git add -A` never stages it; it is
  already a factory path (`_FACTORY_TOP`) for the changed-files
  derivation and the view-violation check. The repository listing
  (`repo_listing`, moved to `views.py`) never names factory artifacts —
  without this, the accumulating frames would crowd the 120-entry listing
  until the repository itself disappeared from it.
- **The typed carrier is unchanged.** `AgentSend` keeps its shape and
  `for_role` keeps the barrier; the graph, validation, escalation,
  counters, and the deterministic fakes are untouched. Only the last mile
  changed: the seven prompt builders became a dossier writer plus a
  constant frame renderer in `OpenCodeAgent.send`.

`workflow.md` (a shared description of the machinery) was considered and
deliberately deferred: the skills stay self-contained, one home per fact.

## Consequences

- The `E2BIG` class of failure is gone for every role and any future
  input, not just the reviewer's diff.
- Every round is inspectable end-to-end: the inbox the role read, the
  outbox it produced, the memory it left — on disk, per round, per role.
- The one new failure mode is an agent skipping the mandated first read;
  the skills make reading the contract and the frame names exactly one
  file. Verifying reads from the send's NDJSON tool events is a possible
  later hardening.
- Delegates now see the original prompt as context (policy change), and
  the reviewer's diff is delivered as a file of unbounded size.
- The `repo_context*` state fields are now redundant (the view file is
  recomputed per send) and can be retired in a later cleanup.
- The unwrapped `OSError` from a failed exec remains a separate, small
  hardening candidate: the sandbox wrapper should surface it as a typed
  `AgentFailure` instead of crashing the node.
