# ADR 0052: Activity is a file of its step

- Status: Accepted
- Date: 2026-12-30
- Superseded in part by: ADR 0053 (no phase events)

## Context

What agents thought and did went into the event table as `log` events, with tool input cut after 2000
characters and without the tools' results. The step folders already have everything else of a step.

## Decision

- **Each step has one `activity.jsonl`**: a line per entry, with its time, kind, and attempt. Entries are
  added while the step runs, complete and never cut.
- **Tool results are recorded**, under the same `call` as the tool call.
- **The event table keeps only what is about the run**: its status, its phases, and a cancellation.
- **What a check printed stays in its own file.** The activity only says that the check ran.
- **Run state names files.** The human's remarks are no longer copied into it. Texts for a decision are
  no longer cut, and the reason of a cancelled run no longer repeats a report.

## Consequences

- An activity file can become large, as it contains every file that an agent read. Nothing deletes it:
  OpenFactory keeps every run.
- Runs of earlier releases have no activity files.
