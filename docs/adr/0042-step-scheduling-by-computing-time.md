# ADR 0042: Runs take turns by computing time

- Status: accepted
- Date: 2026-12-30
- Amends: ADR 0003 (state, events, queue, and checkpoints)

## Context

The worker executed one run until it paused or finished. A planning run could not progress while
another run was being implemented.

## Decision

- **One run still executes at a time.** Runs take turns between graph nodes, through LangGraph's
  static breakpoints (`interrupt_after`) and a resume from the checkpoint with no new input.
- **Computing time** (`computing_seconds`) is the wall-clock time a run was executing, including
  agent rounds and checks. Queued time and waiting for the human do not count.
- **Scheduling time** (`scheduling_time`) advances with computing time.
- **Lowest first.** The worker claims the queued run with the lowest scheduling time, the oldest on
  a tie.
- **Late joiners do not catch up.** A new run, or one returning from waiting for the human, has its
  scheduling time raised to at least the lowest one among the other queued or running runs,
  counting the step in progress. It is never lowered, and computing time does not change.
- **Yielding happens at step boundaries.** A run yields if a queued run has a strictly lower
  scheduling time. It goes back to `queued` with its workspace, conversations, attempt count, and
  checkpoint. A run whose next step only asks the human does not yield.
- **Events** `run.yielded` and `run.continued` record the turns.

## Consequences

- A short run waits at most for the step in progress, if it is then due. A step is never preempted.
- A yielded run survives a restart. A run interrupted in the middle of a step still fails, and that
  step's time is lost if the process is killed.
- LangGraph's recursion limit applies to each invocation, so it no longer bounds a whole run. The
  attempt and delegate bounds do.
