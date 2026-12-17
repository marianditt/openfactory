# ADR 0017 — Cancelling a run, even mid-phase

- Status: Accepted
- Date: 2026-12-13

## Context

A run can take a long time, and it can go wrong in a way only a human notices: an agent
stuck in an endless loop, a gate that hangs, a task the user simply no longer wants. The
pieces for cancellation already existed — a `cancel_requested` flag in SQLite, guard
nodes that raise `RunCancelled` between phases, a terminal `cancelled` status, a cancel
button in the cockpit — but the guard nodes only run *between* graph nodes. A run stuck
*inside* one long node never reached a guard, so "cancel" did nothing: the factory kept
looping (and kept its sandbox container running and spending tokens) until the 30-minute
sandbox timeout turned it into a *failure*. Worse, nothing stopped the container, and a
run that reached a pause landed in `needs_input` with a stale request still set.

The requirement: cancelling a run must actually stop it, quickly, from wherever it is.

## Decision

- **The request is a flag, not an in-memory signal.** `POST /api/runs/{id}/cancel` writes
  `cancel_requested` on the run row (queued/paused runs are cancelled immediately). The
  flag survives restarts, works across processes, and is now part of the public `Run` so
  clients can render a "cancelling" state. `finish_run` always clears it: a terminal run
  never reads as "still cancelling", and a request that raced the run's completion is
  dropped with it.
- **The runner races the graph against a cancellation watcher.** While a run executes,
  the runner polls the flag every `OPENFACTORY_CANCEL_POLL_SECONDS` (default 2s). When
  it fires, the in-flight graph task is *cancelled* — mid-node, no guard needed — and the
  run is closed out as `cancelled` (session closed, pending interrupts cancelled).
- **A cancellation beats a pause.** If the graph completes with an interrupt while a
  request is outstanding, the run is cancelled instead of parked in `needs_input`; an
  answered question must never resurrect a run the user asked to stop.
- **No sandbox outlives its run.** `DockerSandbox.run` treats `CancelledError` like its
  timeout: kill the docker client *and* `docker rm -f` the container (killing the client
  alone leaves the container running). Every managed container now also carries an
  `openfactory.run` label, and the cancel path sweeps by that label as a backstop — so
  even a cancellation that raced the container's start, or was absorbed on its way out
  of the graph, cannot leave a job burning.
- **Two ways in.** The cockpit's Cancel button (which shows "Cancelling…" while the
  worker stops the run) and `openfactory cancel [RUN_ID]` from the terminal; without an
  id the CLI cancels every active run. Both are the same API call.

## Consequences

- Cancel latency is bounded by the poll interval (default ~2s), not by the phase length.
- Backend shutdown reuses the same teardown: the worker cancels the executing run, which
  now stops the sandbox container instead of leaving it for the startup reconciler.
- The LangGraph checkpoint of a cancelled run stays mid-node and is simply never resumed
  (a cancelled run is terminal); the startup reconciler closes any leftover session.
- The flag is per-run and single-worker, so polling one row per executing run is
  negligible; a future multi-worker split can trade the poll for a signal without
  changing the API or the store.

> **Update:** the `guard` nodes are gone. Every node now checks `cancel_requested`
> on entry via a wrapper, so cancellation is observed at every phase boundary
> without an extra state; the watcher still covers mid-node requests. The gate
> escalation's **Cancel** choice raises the same `RunCancelled` path rather than
> failing the run.
