# ADR 0024 — Resuming a run cancelled at escalation, for verification only

- Status: Accepted
- Date: 2026-12-17
- Amended by [ADR 0029](0029-orchestrator-routing-and-brief-relay.md): `OPENFACTORY_ESCALATION_THRESHOLD`
  and `gate_failures` are now `OPENFACTORY_ATTEMPTS` and the shared `attempts` counter
  (conflicts, gates, and reviewer rejections all count; clarify never does).

## Context

ADR 0017 made the escalation decision's **Cancel** choice terminal: when the agent
cannot make a QA gate pass within `OPENFACTORY_ESCALATION_THRESHOLD` failed rounds, the
human may stop the run, and it lands in `cancelled`. But "the gate keeps failing" has two
very different causes. The change may be broken — or the *checks around it* may be: a CI
config the repo lost, a toolchain the gate image lacks, a flaky suite, a broken
`setup_command`. Cancelling was right either way; what was missing was the recourse for the
second case. `POST /runs/{id}/retry` starts a brand-new run that re-implements from
scratch — paying agent tokens for work that may already be correct, and abandoning the
one commit the cancelled run had already produced.

The evidence for "this run was cancelled at escalation" is already durable: an answered
`graph_decision` interrupt whose choices were exactly the gate's Continue/Cancel and whose
response was **Cancel**. Nothing about *why* the gate failed needs to be recorded, so a
resume can be offered much later — after a factory upgrade, after unrelated runs — and it
can stay a purely human judgment: the operator fixes the checks (or their infrastructure)
on the base branch, then decides the run deserves another hearing.

## Decision

**A cancelled-at-escalation run can be resumed for verification only — never re-entered
as an active implementation.**

- **Eligibility is the escalation answer, nothing more.** A cancelled `implement` run
  whose gate decision was answered **Cancel** qualifies
  (`Store.escalation_cancel_eligible` matches the interrupt by kind, response, and exact
  choices, so the plan workflow's `graph_decision` can never be mistaken for it). No
  factory, repository, or workspace state is checked: a resume whose prerequisites no
  longer exist (e.g. the checkpoint was wiped) fails the run through the normal error path
  with a clear message, which is exactly the operator feedback wanted. Resuming is always
  a human action — `POST /api/runs/{id}/resume-verification` (the cockpit's
  **Resume checks** button, shown where the Cancel button appears during a run) — never
  automatic, never queued on the run's behalf.
- **Verification only, via the checkpoint, not the prompt.** The runner re-parks the
  cancelled run's LangGraph thread *as if `commit` had just finished*
  (`aupdate_state(..., as_node="commit")`, with `resume_verify` marking the re-entry in
  state). The next node is `rebase`, so the run does `rebase → checks → tests →
  publish/…` — and nothing else. No prompt goes back to the agent session, and the run's
  single commit is not amended: the resumed graph judges the exact change that was
  cancelled, against the current check configuration.
- **The failure count is not reset.** `gate_failures` stays at or above the threshold,
  so the *first* failing gate after a resume routes straight back to `escalation` —
  incremented, never forgiven. The escalation then offers the same choices as before:
  **Continue** buys a fresh fix batch through `code` (the pre-existing semantics, count
  reset), and **Cancel** ends the run as cancelled-at-escalation again, which makes it
  eligible for another verification resume.
- **Rebase semantics are unchanged (ADR 0021).** This is the feature's engine: the
  rebase is what picks up the operator's checks-infra fix from the latest base and moves
  the run commit onto it. Conflicts along the way are resolved by the agent session —
  reopened on demand, since closing at cancellation is idempotent and reattach is by
  instance id — bounded per rebase, never counted as gate failures, never escalated.

`resume_verify` is a run-row flag like `resume`: set by the API when the human resumes,
cleared by the runner when execution starts (a crash in between leaves a queued run that
the worker simply claims), and cleared by `finish_run` so no terminal run reads as
resumable-in-flight.

## Consequences

- The two post-mortem beliefs about a cancelled run each get a button: **Retry** for "the
  change was wrong" (a fresh run), **Resume checks** for "the checks were wrong" (the same
  run, re-judged). Nothing about the run's history is rewritten — the event stream gains
  a `run.resumed_verification` marker, and a system diagnostic records who asked.
- A verification resume that crashes mid-flight is marked `failed` by the stale-run
  reconciler, like any interrupted execution; it does not silently requeue. The operator
  can retry the *task* (fresh run) — the cancelled-at-escalation record itself is gone,
  which is the honest outcome of an interrupted verification.
- The escalation interrupt's choices became domain constants (`models.GATE_*`) instead of
  graph locals: the store now needs them to recognize eligibility, and constants shared
  by import cannot drift from the strings the graph compares.
- A resumed run that passes everything publishes, is reviewed, and merges exactly as a
  never-interrupted run would — including closing the agent session in `done`; the
  earlier close at cancellation makes that a no-op, not a double-close problem.
