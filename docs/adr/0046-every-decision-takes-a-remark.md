# ADR 0046: Every decision takes a remark

- Status: Accepted
- Date: 2026-12-30
- Amends: [ADR 0019](0019-button-only-decisions.md)

## Context

ADR 0019 made decisions button-only, so that text can never be read as an action. Only an
escalation took a note, and only when it continued with an agent round. A human who wanted to say
"do this, but also mind that" had no way to: the pull request review, the plan confirmation, and
granted quality exceptions refused the text. **Leave open** ended a run without deciding anything.

## Decision

- **A decision is a choice and an optional remark.** The choice alone selects the action, compared
  by equality as before. The remark never changes what the choice does.
- **A remark always reaches someone.** It waits for the next agent that decides something, is added
  to the filed issues, is the feedback on a plan, or becomes a comment on the pull request. The
  table is in [architecture](../architecture.md#6-human-in-the-loop-protocol). It is always saved
  with the run and shown in its log.
- **The tester and the implementer get remarks through the orchestrator only**, like everything
  else the human says (ADR 0045).
- **The pull request review approves or rejects.** `Leave open` is gone. Any other value fails the
  run and leaves the pull request untouched.

## Consequences

- A remark beside **Approve and merge** does not change the code: the change is merged right away.
  The cockpit says so next to the field.
- The comment is posted under the account of the configured GitHub token.
- A pull request that should wait keeps its run waiting for the review.
