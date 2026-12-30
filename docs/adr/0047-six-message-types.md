# ADR 0047: Six message types

- Status: Accepted
- Date: 2026-12-30

## Context

What agents, the factory, and the human tell each other has many shapes today: result lines, prose
sections, state fields, and reports. A reader cannot see what a step received or passed on, and
nothing shows where information got lost.

## Decision

- **Six types cover everything**: `task`, `question`, `answer`, `result`, `plan`, and `commit`, as JSON
  files with fixed fields. See [messages](../messages.md).
- **Nothing is optional.** Every field is written, also when it is empty, and unknown fields are
  refused. A missing piece is an error that names its field, never a silent gap.
- **A message names no receiver**, except a `task`. Most messages have several readers. Who received
  what is recorded once, with the step.
- **Nothing is told twice.** A failed command is an entry in `commands`, and failed tests are in the
  JUnit file it names. Neither is repeated as a problem.
- **Problems have kinds** with their own fields, because one shape for all of them lost numbers,
  fingerprints, and code.

## Consequences

- Reading failed tests means reading JUnit, as the orchestrator does today.
- The human's own words are never forced into requirements; only agents have to write them.
- The formats exist before the steps use them. Until then runs work as before.
