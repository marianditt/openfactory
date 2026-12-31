# ADR 0053: The steps are the only history of a run

- Status: Accepted
- Date: 2026-12-31
- Supersedes in part: ADR 0052 (the event table keeps a run's phases)

## Context

The pipeline in the cockpit replayed `phase.started` and `phase.finished` events. They told the same
story as the step folders, in a second place and in other words.

Every agent also got a list of the repository's files. It was cut after 120 files, and the agent can
search the files themselves. The tester and the implementer did not learn the patterns that decide
what they may change, so a new file could break a rule they did not know.

## Decision

- **There are no phase events.** The pipeline and the list of steps are read from the same steps.
- **An event says only that something changed.** Whenever its stream opens, the cockpit reads the run,
  its questions, its steps, and its diff again. It never needs an event that it missed.
- **A waiting step says what it asks** (`asks`), so that waiting for an AI account is not shown as
  waiting for the human.
- **`view.md` has rules, not files.** The tester and the implementer get the declared test patterns: the
  one may change only what matches, the other only what does not. All others learn that they may read
  everything and change nothing.

## Consequences

- The implementer knows the patterns of the test paths. It still sees no test, and the merge still
  refuses a change to one.
- The pipeline of a run from an earlier release is not shown, as it has no steps.
- The pipeline shows for each visit how it ended, how long it took, and where the run went, instead of
  the text of an event.
