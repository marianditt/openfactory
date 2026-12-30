# ADR 0043: Gate results are files, and defects are never out of scope

- Status: accepted
- Date: 2026-12-30
- Superseded in part by: ADR 0050 (every step leaves its result)
- Amends: ADR 0014 (the checks gate), ADR 0033 (the run dossier), ADR 0039 (the quality gate)

## Context

The gate kept the last 2,000 characters of a failed check and 6,000 of a round. In one run two tests
failed, and the orchestrator got the end of one traceback, a third of it noise from build tools. The
rest existed nowhere, so it asked the human, who did not have it either. A check that ran too long
lost all of its output. The quality gate cut its report at 16,000 characters per role.

The agents were also told to prefer small changes and to do nothing but the change, so defects they
came across were left for later.

## Decision

- **Every gate round is a directory,** `orchestrator/gates/<number>-<gate>/`, with the complete
  output of every step in a file of its own and a record of how each step ended. Passed steps are
  kept too. The quality gate writes one file per role.
- **State, events, and inboxes name the round** and never carry its content. The inbox lists the
  steps, how they ended, and their files. As long as the latest round failed, later inboxes list it
  as well, so a model that takes over finds it.
- **Only the orchestrator's view contains the files.** The barrier between tests and source stays.
- **Output is complete and in order.** Both streams of a check are one. A check that is stopped
  keeps what it wrote. Terminal codes are removed and very long lines are folded, because agents
  read files by lines. Past 20 million characters the beginning and the end are kept, with a note
  about what is missing; only a command that never stops writing gets there.
- **One reports page per run** lists the rounds and offers each file. It replaces the download of
  the quality report.
- **Features: only what was asked. Defects: nothing is out of scope.** Every coding role and the
  implementation reviewer work by this rule. Definite defects are fixed in the same run, whoever
  caused them. Suspicions are reported and looked into, not fixed blindly.

## Consequences

- How much a report says still depends on the check's command. OpenFactory choosing the commands
  itself, with test results in a common format, is a later step.
- A brief is still limited to 20,000 characters, so many findings take several rounds.
- The files live in the run's workspace and are as old as it is.
- Quality reports of earlier runs stay in the database but are no longer shown.
- The first runs on an existing project can change more than their task.
