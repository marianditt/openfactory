# ADR 0041: The orchestrator sets the test globs

- Status: accepted
- Date: 2026-12-29
- Amends: ADR 0027 (manifest-driven test layout), ADR 0031 (hub-and-spoke relay), ADR 0034 (agents
  mount their view)

## Context

`openfactory.yaml` decides which files are tests, and no agent could change it. A tester that needed
a place no glob covers crossed its view, and the run stopped for the human. An implementer could
create a new app under `src/`, but nobody could register it, so the next run was refused at
`prepare`. A task like "make the test globs tighter" could not be done at all.

## Decision

- **The orchestrator has a tool, `set_test_globs`.** It replaces one app's test globs, or registers
  a new app. The orchestrator already sees every file and decides who works next. The delegates do
  not get the tool: its answers would tell them the names of files they must not see.
- **No existing file changes sides.** The tool compares every file before and after the change, and
  refuses one that turns source into a test or a test into source. Source is whatever no glob
  matches, so the two cannot overlap and need no separate check.
- **It also refuses what the next `prepare` would refuse,** such as globs that reach into another
  app, and globs that leave an app no source.
- **A refusal helps.** It names the files or the glob, says what to do instead, and writes nothing.
- **The tool makes the change,** like `bulk_files` does. The manifest returns with the round, for
  this role only, whatever the round decides. The next delegate's view is built from it.
- **One program, two tools.** `bulkfiles` is now `factory-tools`, and each role is given one tool.

## Consequences

- The change is part of the run's commit, and the human sees it in the pull request.
- Moving tests takes three steps: add the new glob, move the files, remove the old glob.
- The rules for globs exist in Go and in Python. Both test suites run the cases in
  `docker/agent/tools/testdata/globs.json`.
- A repository without `openfactory.yaml` still needs the human to add one.
