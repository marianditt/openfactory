# ADR 0036 — Agents continue with another model when one reaches its limit

- Status: Accepted
- Date: 2026-12-27
- Amends: ADR 0014 (sessions), ADR 0033 (the run dossier)

## Context

Subscriptions and free models have usage limits that last for hours or days. A run that met one
failed after a few retries, although the user often had another account that could continue.

## Decision

Each agent has an ordered list of models across all accounts. It uses the first one that is
connected and not at its limit.

- **Only limits cause a switch.** Any other error may have its cause in the work itself, and
  another model would hide it. The adapters recognize a limit by its status, never by searching
  the text of an answer.
- **A switch starts a new conversation** with the same brief, the role's memory, and the list of
  files already changed. Conversations cannot move between programs, and replaying one would cost
  more than the dossier, which already holds what matters.
- **The files stay.** The check of a round against the role's view compares the workspace before
  and after the whole round, so it also covers a round that several models worked on.
- **The preferred model returns** at the next round after its reset, or after a cooldown when the
  reset time is unknown.
- **When no model is left, the run pauses** with a `blocked` interrupt that names the earliest
  reset. The same happens when a login has ended. Neither counts as an attempt.

## Consequences

A run can wait for days without losing work. Rounds of one role may come from different models, so
the run log names the model of every round.
