# ADR 0055: A gate's first pass resets the attempts

- Status: Accepted
- Date: 2026-12-31
- Amends: ADR 0044 (what counts as an attempt), ADR 0024 (the attempts of a verification resume)

## Context

All failures of a run share one counter: failed gates, rebase conflicts, and rejections by the
implementation reviewer. A run that needed four attempts for its checks had one left for quality, tests,
and review together, although it moved forward.

## Decision

- Passing a gate for the first time is progress. `checks`, `quality`, and `tests` each set `attempts` to 0
  when they first pass in a run. The run records the gates that have passed.
- A skipped or unavailable gate has not passed.
- A pass neither records nor resets while no agent has worked on the change: after a verification resume
  or accepted problems, until a tester or implementer round has run. Rounds of the orchestrator and the
  implementation reviewer do not change the code and do not end this.
- Continue at an escalation keeps the record.

## Consequences

- A run that gets further than before starts with all attempts again.
- A run that goes in circles passes nothing new, so it still stops at the limit. Each gate resets the
  counter only once, so the resets are bounded.
- A run cancelled at the limit and resumed for verification asks the human at its next failed gate.
