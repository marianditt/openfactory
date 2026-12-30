# ADR 0032 — Closed decision protocol, structural repair, and human escalation

- Status: Accepted
- Date: 2026-12-25
- Superseded in part by: ADR 0051 (a second attempt after every broken rule)
- Superseded in part by: ADR 0049 (agents hand in messages through tools)
- Amends: ADR 0029 (orchestrator routing and brief relay), ADR 0031 (hub-and-spoke relay)

## Context

A production run failed with `the orchestrator returned no usable delegate
decision` even though the orchestrator had clearly decided to commit: it
printed a paragraph of prose followed by an `OPENFACTORY_RESULT:` line whose
deeply nested commit object was missing its final closing brace. The strict
parser found no valid JSON, reduced the round to a summary carrying the prose,
and the graph failed the run at `_validate_done`, violating the standing rule
that runs never fail on a decision boundary — they involve the human.

OpenCode's headless `run` has no schema-constrained output mode, so an agent
cannot be *forced* by the model API to produce a valid decision. The factory
can still make an invalid decision impossible to act on, and give the role
every chance to produce a valid one before handing the decision to the human.

## Decision

A structured role's decision is a closed set validated at the boundary, with
one in-session correction and a human escalation — never a degraded guess
and never a failed run.

- **Closed option set in the skill.** The orchestrator's contract lists each
  of the three exact `delegate` shapes (`tester`, `implementer`, `commit`)
  separately, requires the `OPENFACTORY_RESULT:` line to be the entire final
  message with every object closed, and states that all four commit fields
  and an exact `version` are mandatory. The reviewer's contract states its
  exact verdict shapes the same way. Stale prohibitions on naming declared
  test paths in a brief are removed: path pointers are allowed, only file
  content is gated by role views.
- **Structural repair, never semantic invention.** `_extract_json` completes
  only missing trailing `}` / `]` delimiters of an otherwise parseable
  sentinel object, then hands the result to the same strict Pydantic
  validation as before. No field or value is ever synthesized; an incomplete
  decision still fails validation.
- **One correction round in the role's own session.** When a done result
  still fails the typed contract, `_send_validated_round` re-sends once to
  that role's persistent session with the exact contract violation in
  `<latest_answer>` and the original round context intact. The role may
  return a valid decision or a valid clarifying question. A malformed line
  can never route into a delegate, commit, or publish.
- **Protocol-breach escalation.** If the correction round also fails,
  `protocol_breach` (`ProtocolBreach` in state, `EscalationOrigin.PROTOCOL_BREACH`
  in the interrupt) parks the run on the human with the violation text,
  uncounted. Continue is surgical: it clears only the breach flag and returns
  to the role that breached (`orchestrator` or `reviewer`) with the human's
  optional note; Cancel ends the run as `cancelled`. No run fails over an
  unusable decision.

## Consequences

- An agent that drops a brace or writes prose around its decision no longer
  breaks a run: the common structural slip is repaired, the rest is
  corrected in-session, and a persistent breach becomes a human decision.
- Validation stays strict — no option outside the closed set can be acted on,
  and no missing field is guessed. The escalation surface adds one origin
  whose Continue returns to the breaching role rather than always the hub.
- Repeated cockpit-driven upgrades stay anchored to the host state directory:
  the detached Compose helper now passes `PWD` as the host state path so
  `${PWD}` interpolation in a recreated stack does not point the next
  upgrade at the helper's `/app` working directory. (This did not work: the
  helper's shell resets `PWD`. The stack file no longer uses it; every path
  derives from `OPENFACTORY_STATE_DIR`.)
