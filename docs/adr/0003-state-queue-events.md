# ADR 0003 — SQLite for state, events, queue, and checkpoints

- Status: Accepted
- Date: 2026-12-10

## Context

We need lightweight durability for runs, an event log for SSE replay, a job queue, and LangGraph
checkpoints. Production databases/queues are explicitly deferred, but we must be able to swap them
later. v1 runs one job at a time.

## Decision

- **SQLite** (one file) for `runs`, `events`, `interrupts`, plus LangGraph checkpoints (separate
  SQLite DB via `AsyncSqliteSaver`).
- The **queue is the `runs` table**: the worker atomically claims the oldest `queued` run
  (`queued → running`). Resumes re-queue the same run with a `resume` flag. (Amended by ADR 0042:
  the claim is by lowest scheduling time, and runs take turns between graph steps.)
- **One worker** processes runs sequentially.
- **SSE** for live updates. Events are appended to `events` and fanned out to in-process
  subscribers; reconnects replay from `Last-Event-ID`.
- Repositories (`store`) and the event bus isolate persistence details so Postgres/Redis/native
  queues can replace them without touching the API or graph.

## Consequences

- Zero-ops, easy backup, deterministic local dev.
- Single-writer limits and no cross-process fan-out yet; acceptable until the worker is split.
- `events` grows unbounded; retention/compaction is not implemented.
