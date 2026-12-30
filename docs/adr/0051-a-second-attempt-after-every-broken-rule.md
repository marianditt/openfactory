# ADR 0051: A second attempt after every broken rule

- Status: Accepted
- Date: 2026-12-30
- Supersedes in part: ADR 0032 (closed decision protocol and correction round), ADR 0034 (role views)

## Context

An agent that handed in nothing valid got a second attempt. An agent that changed a file outside its
view, or committed during a rebase conflict, did not: the run asked the human at once. Three kinds of
decisions meant the same to the human.

## Decision

- **Every broken rule gets one correction in the same conversation.** Only when the second attempt
  breaks a rule, too, does the human decide.
- **A change outside an agent's view never reaches the workspace.** The merge of the view refuses it and
  keeps the agent's other changes. It is the one place that judges changes; the check of the workspace
  afterwards is gone. Agents that only read change nothing at all.
- **One origin, `violation`,** replaces `protocol_breach`, `view_violation`, and `conflict_ignored`. The
  factory's `result` names each broken rule.
- **After a change outside its view, Continue goes to the orchestrator**, because the same task would end
  the same way. Otherwise it repeats the round.

## Consequences

- A rejected change is gone. Its file is named in the correction and in the result.
- Nothing is counted, as before.
