# ADR 0049: Agents hand in their messages through tools

- Status: Accepted
- Date: 2026-12-30
- Supersedes: the result line and its repair in ADR 0032, and the outbox in ADR 0033

## Context

Every agent ended its answer with a line of JSON. The factory had to find it in prose, repair it, and
guess when it was missing. An agent learned about a mistake only after its round had ended, and each
format was written three times: in the parser, in the skill, and in the cockpit, which hid it again.

A file that the agent writes itself was the alternative. It would give the read-only agents write
access, and a mistake would still show only after the round.

## Decision

- **An agent ends its round by calling a tool**: `send_task`, `send_commit`, `send_result`,
  `send_plan`, or `ask`, depending on its role. The factory's own tool server offers them, the same way
  in every AI program.
- **The tool refuses a wrong call at once** and names the fields, so the agent corrects itself in the
  same turn.
- **The format is defined once.** The tools' schemas are generated from the
  [message types](0047-six-message-types.md); skills do not describe them.
- **The factory decides.** It checks the message again, also against the state of the run, and
  completes it with everything it knows itself.
- **The message is a file** in the step's `out/` folder. State and `step.json` only name it. The next
  agent gets that file unchanged.
- **Nothing is read from an answer.** Without a valid message the agent gets a second attempt, then the
  human decides. This is the same for every role; before, some failed the run.

## Consequences

- A model has to be able to call tools. Every agent already needs that to read files.
- `message.json` in the agent's container is written by the tool, but an agent that may edit files
  could write it, too. That gains nothing, because the factory checks it either way.
- Runs that were paused by an earlier release cannot continue.
