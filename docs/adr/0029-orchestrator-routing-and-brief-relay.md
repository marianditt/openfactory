# ADR 0029 — Orchestrator routing and brief relay

- Status: Accepted
- Date: 2026-12-23
- Supersedes: ADR 0026 (the drafter-led four-agent implement relay)

## Context

ADR 0026 put a **drafter** at the head of the implement relay: it read the task and
authored a structured implementation plan (`goal`, interfaces, acceptance criteria,
steps, known bugs, optional pseudo code) that rode into the tester's, implementer's,
and reviewer's prompts. That design bought an upfront plan, but it also made the
drafter a central author of the work rather than a router:

- Every gate failure and every reviewer rejection re-entered `draft` first. The
  drafter was the only node that could decide what the next round should be, so a
  failed lint check or a conflict in a single file sent the whole plan back through
  drafting, testing, and coding.
- A rebase conflict went straight to the implementer, with the raw conflict report
  in its prompt. The implementer — not a coordinator — decided how to resolve a
  conflict that could belong to the tests, the source, or both.
- The plan was a second authoritative artifact next to the task. The reviewer had
  to rank the task over the plan, and the plan's shape became a large part of the
  graph's validation and test surface.

What the relay actually needs at its entry point is **routing and relaying**, not
authorship: one read-only role that receives every new input (the initial task or
issue, reviewer feedback, failed gate reports, rebase-conflict reports), decides
which delegate — the tester, the implementer, or both in sequence — should take the
next round, and writes a focused **brief** for that delegate alone.

## Decision

The implement workflow replaces `draft` and the drafter with **the `orchestrator`
node and the orchestrator role**. The orchestrator is a read-only role that **routes and relays only**:
it is the single entry point for every round of the implement workflow.

```
prepare → orchestrator → tester → orchestrator → implementer → commit → rebase → checks → tests → reviewer → publish → pr_review → merge → done
```

- **`orchestrator` is the single entry point.** `prepare`, failed `checks`/`tests`
  gates, reviewer rejections, rebase-conflict reports, and the `Continue` branch of
  `escalation` all enter `orchestrator`. It decides, for the round it is handling,
  which delegate acts next and relays a per-role brief; it never authors
  architecture, design, acceptance criteria, code, or tests.
- **A delegate decision is validated as a whole.** The orchestrator's typed
  done payload carries `delegate` — `role` (`tester` or `implementer`) and a
  non-empty `brief`. An unshaped decision,
  an unknown role, or a blank brief is never guessed into a routing: the role
  gets one correction round in its own session, then the run escalates to the
  human with origin `protocol_breach`, uncounted. A brief may name paths (including declared test paths for the
  implementer or source paths for the tester) to point at relevant locations;
  only file *content* is gated by the role view, not path mentions in the brief.
- **TDD order and one delegate per round.** The orchestrator delegates to the
  tester before the implementer on a fresh change: `orchestrator → tester →
  orchestrator → implementer`. Each node's decision names one delegate; when both must act,
  the orchestrator chooses them in sequence across rounds.
- **Briefs enforce the information barrier.** A delegate receives *only* the
  orchestrator's brief plus its own frozen view and its clarification answer — never
  a raw gate report, a raw conflict report, or the reviewer's sections. The orchestrator
  sees the raw reports, the human sees them in the event stream, and no one else does.
  The tester writes falsifying tests at declared test paths; the implementer works
  from the brief behind the test-path barrier; the reviewer judges the diff against
  the authoritative task or issue alone (no plan, no brief, no gate report).
- **Reviewer rejection sections become `tester` and `implementer`.** A rejection
  carries one actionable section per delegate and the explicit `none` where a
  delegate has nothing to address; an all-`none` rejection or an unshaped verdict
  is corrected once in the reviewer's own session and then escalates to the human
  with origin `protocol_breach`, never failing the run. Every rejection re-enters `orchestrator`, which reads the
  sections and delegates accordingly. Gate failures, rejections, and stopped rebases
  all spend one attempt on the shared `OPENFACTORY_ATTEMPTS` counter, so escalation
  remains the single place the human buys another cycle (`checks`, `tests`,
  `reviewer`, or `conflicts` origin). Continue resets the count and re-enters
  `orchestrator`.
- **Rebase conflicts are delegated by the orchestrator.** A stopped rebase sends the
  raw `ConflictReport` to `orchestrator`, which decides whether the tester, the
  implementer, or both resolve it (in sequence) and writes each delegate's brief.
  The human is asked **only when the delegation is unclear** — through the
  role-tagged `clarify` interrupt with `agent: "orchestrator"` and
  `return_to: "orchestrator"`, whose answer resumes the orchestrator's own session.
  A delegate's conflict resolution round continues the rebase, then re-runs the
  checks and tests gates. A stopped rebase is one attempt on the same
  `OPENFACTORY_ATTEMPTS` counter as gate failures and rejections; reaching it
  escalates with origin `conflicts` rather than failing the run outright.

As before, the tester's and implementer's files land in one commit for the whole
run; fix rounds, rejection rounds, and conflict resolutions amend that commit.

## Consequences

- The factory still runs five agents: the implement relay's orchestrator, tester,
  implementer, and reviewer, plus the plan workflow's planner. The orchestrator
  uses `factory/orchestrator` (haiku/mini class, like `factory/planner`); the
  implementer keeps the historical `factory/coder` alias, and the reviewer and tester
  keep theirs. `KEY_MODELS` and `resolve_model` scope gateway tokens to the new alias.
- The orchestrator is read-only: it is outside `WORKSPACE_FS_AGENTS`, receives no
  `workspace_bulk_fs` tool, and has an explicit tool deny. All skills remain
  factory-owned immutable constants (superseding ADR 0015's operator-editable skill
  files, as amended by ADR 0028).
- `ImplementationPlan`, `implementation_plan`, `_validate_plan`, and the static
  `RELAY_NODES` / `relay_agents` machinery are gone. `models.py` gains
  `DelegateDecision`, `ReviewFeedback`, and the `CONFLICTS` escalation origin;
  `OPENFACTORY_ATTEMPTS` replaces `OPENFACTORY_ESCALATION_THRESHOLD` and
  `OPENFACTORY_CHECKS_ATTEMPTS`; `FakeOrchestratorAgent` replaces
  `FakeDrafterAgent`. ADR 0030 later removes the compatibility shims this ADR
  kept (the dict-shaped checkpoint fields and the `graph_decision` overload).
- Agent inputs and outputs are strongly typed. `AgentRunner.send` takes a single
  `AgentSend` Pydantic model whose `for_role` method enforces the information
  barrier structurally. ADR 0030 turns the result into a closed discriminated
  union (`AgentQuestion` / `AgentDone` / `AgentFailure`) whose `done` member
  always carries its role-typed `AgentResultDone` payload (`DelegateDecision`,
  `ReviewFeedback`, `PlanProposal`, or changed paths), and makes the checkpoint
  state carry the same models (`AgentHandle`, `ConflictReport`,
  `DelegateDecision`, `ReviewFeedback`, `PlanProposal`, `IssueLink`) instead of
  untyped dicts.
- The cockpit's phase graph mirrors the `orchestrator` node and its edges:
  `orchestrator → tester → orchestrator → implementer`, failures and rejections
  routing back to `orchestrator`, `clarify` including the orchestrator as an
  asker, and `escalation`'s `continue → Orchestrator`. `AgentsPage` shows the
  orchestrator in the implement roster.
- Amended 2026-12-23 by
  [ADR 0030](0030-breaking-cleanup-typed-state-and-one-vocabulary.md): the
  agent nodes carry their roles' names, the escalation is its own phase and
  interrupt kind, and every graph decision is no longer one overloaded
  `graph_decision`.
- Amended 2026-12-24 by
  [ADR 0031](0031-hub-and-spoke-relay-orchestrator-decides-commit.md): the
  relay became hub-and-spoke — the orchestrator's decision gained the
  `commit` routing with its structured `CommitDecision`, both delegates
  always report their results back to the hub, and the fixed
  `implementer → commit` edge is gone.
- Every implement round may ask at most one question through the role-tagged
  `clarify` interrupt (ADR 0028), including the orchestrator; a question never
  counts as an attempt and never escalates.
- Verification-only resume (ADR 0024) still re-runs the gates and the agent review
  from after `commit`, so a resumed run is re-judged against the possibly-fixed base
  before it publishes.
