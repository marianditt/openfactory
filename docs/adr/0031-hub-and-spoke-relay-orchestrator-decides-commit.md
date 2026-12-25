# ADR 0031 — The hub-and-spoke relay: the orchestrator decides commit

- Status: Accepted
- Date: 2026-12-24
- Amends: ADR 0029 (orchestrator routing and brief relay)

## Context

ADR 0029 made the orchestrator the relay's single entry point, but the graph
around it still had fixed edges: a delegate decision could name only the
tester or the implementer, the implementer's round flowed straight into
`commit`, and only conflict rounds looped back through the hub. Three gaps
followed from that shape:

- The orchestrator could never decide *when the relay's work was done*.
  Committing was an automatic consequence of the implementer finishing, so
  the hub routed every round except the one that ends the relay's work.
- Neither delegate's result reached the orchestrator as data. The
  implementer never returned to the hub at all, and the tester's round
  ended in state changes the orchestrator's frozen listing could not see —
  the hub decided the next step without the work's actual result.
- Nothing bounded the relay itself. The `attempts` counter bound gates,
  rejections, and conflicts, but an orchestrator that kept re-delegating
  could loop tester ↔ implementer forever without ever reaching a gate.

## Decision

The implement workflow becomes **hub-and-spoke**: the orchestrator is the
only node that routes, and every other relay node either reports back to it
or is automation it commands.

```
prepare → orchestrator ⇄ {tester, implementer} → commit → rebase → checks → tests → reviewer → publish → pr_review → merge → done
```

- **The decision is three-way.** `DelegateDecision.role` becomes
  `tester` | `implementer` | `commit`. A delegate round carries the
  non-empty brief that is that role's whole round-specific input; the
  `commit` decision — the relay's completion signal — carries a structured
  `CommitDecision`: the commit message, the version impact
  (`patch`/`minor`/`major`), and the merge request's own title and
  description. The automation, never an agent, applies it: the message
  rides the git commit, the title and description ride the pull request,
  and the version impact is recorded in the event stream and the PR body.
  The factory never bumps version files itself. A `commit` decision while
  a rebase conflict is unresolved is never executed: the edge is
  unavailable (the skill and the conflict-round prompt both say so), the
  round is uncounted, and the first violation escalates to the human at
  once with origin `conflict_ignored` — never a run failure. Its Continue
  is surgical: only the violation flag clears, the counters keep their
  counts, and the conflict stays in place for the orchestrator to
  delegate.
- **Both delegates always report back.** Every completed tester /
  implementer round returns to `orchestrator` carrying a `DelegateResult`
  — the role, the summary the agent authored, and the changed paths the
  factory derived from the workspace — which is all the orchestrator ever
  sees of that round; no other role receives it. No agent reports changed
  files: the node snapshots the workspace before and after each round
  (factory furniture and git metadata excluded — the factory rewrites the
  bundle inside every send, and git excludes those paths from the run's
  commits) and the derived set is the authority, validated against the
  acting role's view on done rounds and question rounds alike: every path
  the tester changed must match a declared test glob, and none of the
  implementer's may — a violation is never accepted: the round is uncounted
  and escalates to the human at once with origin `view_violation`, naming the
  path, rather than failing the run.
  The one exception to the return keeps the rebase safe: a conflict
  resolution round ends by continuing the stopped rebase directly (the
  automation stages the resolutions).
- **The hub sees the work as it stands.** The orchestrator's repository
  listing is recomputed from the live workspace on every round, so the
  delegates' changes — files created, moved, deleted — are all in view.
  The reviewer's listing is recomputed at review time the same way. Both
  read-only roles keep the full view and have no mutating capability at
  all: every `edit` denied, no `shell`, no bulk filesystem tool — they
  read the full up-to-date workspace, no `.git`, and never write a byte of
  it.
- **Every escalation may carry the human's note.** The escalation
  interrupt accepts an optional free-text prompt beside its choice —
  recorded on the interrupt (an additive `prompt` column), delivered to
  the orchestrator's next round when the choice is Continue, and refused
  for every other decision kind. The note is guidance, never a
  substitute for the choice.
- **The relay is bounded per role.** Each completed delegate round
  increments its role's counter, and more calls to either delegate than
  `OPENFACTORY_ATTEMPTS` without a commit decision escalates with origin
  `delegates` — the orchestrator that never commits cannot loop the relay
  forever. The counters reset the moment the orchestrator chooses `commit`
  (and when the human chooses Continue at an escalation, which resets
  every counter — the surgical `conflict_ignored` Continue above being
  the one exception).
- **The bound is 5.** `OPENFACTORY_ATTEMPTS` defaults to 5 (was 3): the
  factory retries four times, then asks on the fifth attempt — the same
  threshold for the gates, the reviewer, the conflicts, and the relay.

## Consequences

- `models.py` gains `CommitDecision` (message, version, mr_title,
  mr_description) and widens `DelegateDecision` to the three-way role with
  a payload-matches-role validator; `EscalationOrigin` gains `DELEGATES`
  and `CONFLICT_IGNORED`. `agents.base` gains `DelegateResult` and
  `AgentSend.delegate_result`, stripped by `for_role` for every role
  except the orchestrator; the checkpoint state carries `delegate_result`,
  `commit_decision`, `tester_rounds`, `implementer_rounds`, and
  `conflict_ignored`. The `Interrupt` model and the interrupts table gain
  the optional escalation `prompt` (additive column).
- The graph's edges change: `implementer → commit` is gone — `commit` is
  reachable only from `orchestrator` — and both delegates route to
  `orchestrator` on every completed round, to `rebase` only in conflict
  resolution, and to `escalation` past the per-role bound. A refused
  commit-during-conflict routes to `escalation` as well, uncounted. The
  `commit` node consumes the delegate decision, applies the orchestrator's
  message, and stashes the instruction for `publish`, which titles and
  describes the PR from it (legacy checkpoints without a `commit_decision`
  fall back to the old task-line title and summary body). The delegate
  nodes derive each round's changed files from a before/after workspace
  snapshot and validate them against the acting role's view — the tester's
  out-of-glob guard and the implementer's mirror, both now running on
  real file changes (question rounds included) rather than agent-reported
  paths.
- Each work cycle costs one more orchestrator round than before (the
  implementer no longer flows straight into `commit`). The orchestrator
  alias resolves to a cheap model class, so the cost is modest, and the
  round is where the relay's completion is actually decided.
- The skills carry the new contracts: the orchestrator's three routings,
  commit instruction, and the escalation note's arrival; the delegates'
  report-back duty (the summary is the whole report — the factory derives
  the changed files, so the agents never list them); and the read-only
  roles' hard no-write, no-shell deny in the injected OpenCode config.
- The test factory's `FakeOrchestratorAgent` follows the default chain
  tester → implementer → commit, never decides commit while a conflict is
  pending, and follows TDD after a tester round (the tests changed; the
  implementation follows). `FakeAgent` and `FakeTesterAgent` write their
  changes for real and never report changed files; their `rogue_files`
  parameter writes out-of-view paths so the guards are exercised against
  actual file changes. The fakes record the delegate results they were
  sent, and the delegates assert no other delegate's result ever crosses.
- The cockpit's phase graph mirrors the new edges:
  `orchestrator → commit` ("delegates to commit"), both delegates'
  `result returns` curves, and the delegates' `rounds ×N` escalation
  curves. The escalation card offers the human's optional note beside its
  choice buttons, sent with the choice and delivered to the orchestrator
  on Continue.
- In-flight runs checkpointed before this change are cancelled, not
  migrated — the state schema gained keys, per the stated policy in
  `automation/state.py`.
