# ADR 0026 — The four-agent implement relay, with information barriers

- Status: Superseded by ADR 0029 (orchestrator routing and brief relay), which ADR 0030 then rebuilt without compatibility shims
- Date: 2026-12-21

## Context

Through Milestone 3 the implement workflow was one agent doing everything: a single
implementer session received the task, decided how to approach it, wrote the change,
and decided it was done. The quality gates around it could not catch the failure
modes that matter. The static-checks gates verify the *repo's* health — lint, format,
suites passing — not whether the change accomplishes the task that asked for it. The
human PR review (`pr_review`) is the only judge of task fit, and it runs *after*
publishing: the first independent look at the work is a public pull request. Nothing
wrote new tests for the change at all: the implementer's skill asked for a
"well-tested change" while the only tests in the run were the ones the repository
already had.

The single-session design also conflated planning with coding: one conversation held
both, and nothing structural kept the implementer's understanding of the task from
drifting between them.

## Decision

The implement workflow becomes a **relay of four specialized roles**, in fixed order,
behind information barriers — no role sees another role's session, and what each role
may read and write is decided by the manifest (ADR 0027) and its view (ADR 0028):

```
prepare → draft → tester → code → commit → rebase → checks → tests → agent_review → publish → pr_review → merge → done
```

- **`draft` — the drafter plans.** A read-only agent reads the task or issue and
  returns a validated **implementation plan**: the goal; every interface the change
  adds or alters (signature, behavioral contract, module/package location); testable
  acceptance criteria; the ordered steps; the known bugs the change must not
  regress; and optional, guidance-only pseudo code. The plan validates as a whole —
  an unshaped plan fails the run loudly, because a plan that silently drops a step
  is worse than a run that stops. It rides the checkpointed state into the tester's
  and the implementer's prompts; the drafter's conversation never crosses roles.
- **`tester` — the tester writes falsifying tests, before any code exists.** From
  the plan alone, it creates, updates, and deletes test files at the paths the
  manifest declares as tests. Writing tests against the plan — not against an
  implementation — is the point: the tests cannot be shaped to pass whatever the
  implementer happens to write, because the implementer has not written anything
  yet. Its listing carries only the declared test paths; a `changed_files` entry
  outside them fails the run by name. The tests ride the run's single commit like
  any other change.
- **`code` — the implementer codes the plan.** Behind the barrier: every declared
  test path is outside its view — not in its listing, not writable through its
  tools, never named by a gate report. The tests that judge its work are written
  without it and are not its to see.
- **`agent_review` — the reviewer gates publication.** Once both gates pass, a
  read-only reviewer judges the diff against the **authoritative prompt** — the
  original task or issue — with the drafter's plan as context only, subordinate to
  it: a plan that is itself not in line with the prompt is a defect the reviewer
  may, and should, reject, naming the mismatch for the drafter. The verdict is
  binary; **approval publishes** — the reviewer is a quality gate ahead of the human
  PR review, not a publish alternative, and providers without pull requests end at
  `done` with the approved work as the run's whole deliverable.

  A rejection carries structured feedback with **one actionable section per relay
  agent** — `drafter`, `tester`, `implementer`, the explicit `none` where an agent
  has nothing to address. An all-`none` rejection, or a verdict without that shape,
  fails the run instead of looping without content. The relay re-enters only the
  **statically selected** agents, in fixed order: an agent runs when its own
  section or any earlier one is actionable. The re-run amends the single commit,
  rebases, and re-runs both gates before the reviewer judges again; the feedback is
  spent once the relay completes at `code`.

- **Rejections count on the gates' counter.** Gate failures and reviewer rejections
  share one failed-round counter, so the escalation decision is the single place the
  human buys another cycle, whatever kept failing. A failed `checks` or `tests` gate
  loops back to the **drafter** with the report reduced to the implementer's view as
  its relay section: the plan is revised, the tester rewrites its tests, and the
  implementer re-codes — never an implementer fix round. The `escalation` interrupt
  names the failing loop's `origin` — `checks`, `tests`, or `reviewer`. Continue is
  loop-like: the count resets, a gate origin synthesizes drafter-led feedback from
  the already-sanitized report, a reviewer origin reuses the reviewer's own
  sections, and the amended commit moves through rebase → checks → tests →
  `agent_review` again.

The tester's and the implementer's files land in **one commit for the whole run**;
every fix round and every relay re-run amends it, so the published branch always
shows one commit.

## Consequences

- The factory runs five agents (the relay plus the plan workflow's planner), each
  with its own skill, its own gateway alias (`factory/drafter`,
  `factory/tester`, `factory/reviewer`; the implementer keeps historical
  `factory/coder`), its own model picker, and its own session (ADR 0028). Session
  keys must carry every alias (`KEY_MODELS`).
- The skills are the roles' complete contracts, and they are factory-owned immutable
  constants — superseding the operator-editable skill files of ADR 0015 (whose other
  half, per-agent model selection, survives and extends to the new roles; see ADR
  0028).
- `AgentResult` grew the relay's shapes: `implementation_plan` for the drafter,
  `approved`/`feedback` for the reviewer. The test factory grew
  `FakeDrafterAgent`, `FakeTesterAgent`, and `FakeReviewerAgent` so graph tests can
  drive the relay deterministically.
- The cockpit's phase graph gained the `draft`, `tester`, and `agent_review` nodes,
  per-asker clarify routing, and the escalation's origin-aware verdict; the agents
  settings page groups the roster by workflow and shows each skill read-only.
- The verification-only resume (ADR 0024) re-runs the gates *and the agent review*:
  the checkpoint re-enters after `commit`, so a resumed run is re-judged by the
  reviewer against the possibly-fixed base before it publishes.
- Every relay agent may ask at most one question per round, through the role-tagged
  `clarify` interrupt (ADR 0028) — a question never counts as a failed round and
  never escalates.
