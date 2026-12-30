# ADR 0019 — Deterministic actions are button-only; free text is for agents

- Status: Accepted
- Date: 2026-12-13

- Amended by [ADR 0030](0030-breaking-cleanup-typed-state-and-one-vocabulary.md): the
  button-only decisions are the distinct `escalation`, `plan_confirm`, and
  `pr_review` kinds — never one `graph_decision`.
- Amended by [ADR 0046](0046-every-decision-takes-a-remark.md): every decision takes an optional
  remark beside its choice, and `Leave open` is gone.

## Context

The PR review interrupt (and the checks gate decision) was answered through the same free-text
field as agent questions. The graph matched the answer by *prefix* — `"approve"`, `"merge"`,
`"lgtm"`, `"ship it"`, `"yes"` merged the PR; `"reject"`, `"close"`, `"decline"`, … closed it;
`"fail"`, `"abort"`, `"stop"`, `"no"`, `"cancel"` failed the run. Anything else silently fell
through to a default.

That turns prose into destructive actions. A human writing "no, looks good actually" or
"approve later, want to check CI first" could merge or close a pull request by accident, and
nothing about the affordance suggested that typing was risky. Free text is a fine input for an
*agent* — it is consumed as context by a model — but it must never select a deterministic
action.

## Decision

- **Decisions are answered with their defined choices, exactly.** `pr_review` and
  `graph_decision` interrupts carry a `choices` list produced from the same constants the graph
  acts on (`Approve and merge` / `Reject and close` / `Leave open`; `Continue` /
  `Cancel`). The graph compares answers by equality only — prefix matching is deleted.
- **The API is the boundary.** `POST …/respond` refuses any answer that is not one of the
  listed choices for decision interrupts with `409`, leaving the interrupt pending. Only
  `agent_question` accepts free text.
- **The cockpit renders what is defined.** Decision cards show choice buttons only — no
  free-text field. A `destructive` list in the interrupt payload marks which buttons are
  danger-styled, so the UI never guesses from label text either.
- **Unrecognized values degrade safely.** If a decision value ever reaches the graph anyway
  (legacy or tampered state), it takes the non-destructive branch: the PR is left open, the
  gate continues and asks again. Prose can never merge, close, or cancel.

## Consequences

- The strings in `automation/graph.py` are the single contract for each decision: the
  interrupt payload, the API validation, and the cockpit buttons all derive from them.
- Old prefix answers (`"lgtm"`, `"reject it"`, …) now behave as unrecognized values: refused
  by the API, non-destructive in the graph. Users answer with the buttons instead — which is
  the only affordance the cockpit offers.
- Free-text answers remain fully supported where they belong: an agent question's answer is
  passed verbatim into the agent session as context.
