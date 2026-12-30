# ADR 0048: One folder per step

- Status: Accepted
- Date: 2026-12-30

## Context

A run visits the same states again and again, and nothing says which visit a log line, a report, or
a model switch belongs to. The records of a run are spread over the database, the project's copy,
and the agents' folders.

## Decision

- **A step is one visit to a state**, numbered across the whole run. Its folder, such as
  `runs/<run>/0007-tester/`, is beside the database and never in the project's copy.
- **A step that waits for the human keeps its number** when the answer arrives, although its state
  runs again from the start. A round that ran out of AI accounts is repeated as a new step.
- **`step.json` says whether the step ran through**, not what came out of it. Failed tests are a step
  that is `done`. Its result is a message ([ADR 0047](0047-six-message-types.md)).
- **An attempt is one try of an agent on one model.** Only agents have attempts.
- **Nothing is stored twice.** A step will list the files it received from earlier steps, and keeps no
  copies of them. Who read a file follows from these lists.
- **The store closes the open step**, because every way a run can end leads through it.

## Consequences

- A run that a restart interrupts fails, as before. Its last step is closed as `failed`.
- Runs from earlier releases have no folders.
- The messages in these folders follow with the steps that write them.
