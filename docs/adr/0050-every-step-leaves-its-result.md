# ADR 0050: Every step leaves its result

- Status: Accepted
- Date: 2026-12-30
- Supersedes in part: ADR 0043 (gate results as files), ADR 0033 (the run dossier)

## Context

Only the agents wrote [messages](0047-six-message-types.md). What the factory did and what the human
said was spread over the run's state, the database, and copies in the agents' folders.

## Decision

- **The human's order is step 0**, `0000-human/out/task.json`. Every agent reads this file. The copy
  `prompt.md` is gone.
- **Every step of the factory writes a `result`** with its commands, problems, changes, and
  references. Complete outputs, JUnit files, and the diff lie beside it.
- **A question lies in the step of the one who asked.** The answer lies in the step that waited.
- **These files are the only copy.** Agents and the reports page read them from there. The separate
  reports per gate round are gone.
- **Only the orchestrator is given the files of a gate**, as before.

## Consequences

- The state of a run names files instead of holding their text.
- Quality findings are read from the result itself. There is no text version of them.
