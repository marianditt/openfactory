# ADR 0004 — Human-in-the-loop through LangGraph interrupts, surfaced only in the cockpit

- Status: Accepted
- Date: 2026-12-10

- Amended by [ADR 0030](0030-breaking-cleanup-typed-state-and-one-vocabulary.md): the one
  `graph_decision` kind is gone — the decisions are the distinct `escalation` and
  `plan_confirm` kinds, beside `pr_review`.

## Context

Agents must be able to ask questions, graphs must be able to request decisions, and humans must
review PRs. All of this must flow through the cockpit; agents never interact with the user directly.
Headless `opencode run` is one-shot and cannot block on native interactive prompts.

## Decision

- Model every human interaction as an **interrupt** with a `kind`
  (`agent_question`, `graph_decision`, `pr_review`).
- Use **LangGraph `interrupt()`** with a SQLite checkpointer. A dedicated `clarify` node calls
  `interrupt()`; the worker stops with run status `needs_input` and stores an interrupt.
- Answering an interrupt stores the response, re-queues the run, and resumes with
  `Command(resume=answer)` under the same `thread_id`. Side effects that must not repeat are placed
  **after** the interrupt.
- Because OpenCode is one-shot, agents emit a structured sentinel
  (`OPENFACTORY_RESULT: {"status":"question", …}`); the runner parses it and the graph decides
  whether to interrupt. This keeps the CLI model while preserving HITL.
- The cockpit exposes one **interrupts inbox** plus inline cards on the run detail view.

## Consequences

- Durable pauses survive process restarts (checkpointer).
- Native OpenCode `question`/permission prompts are not used in M0; a future `opencode serve`
  runner can adopt them behind the same `AgentRunner` interface.
- The result protocol must stay strictly documented and tested.
