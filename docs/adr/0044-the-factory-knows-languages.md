# ADR 0044: The factory knows languages and chooses the commands

- Status: accepted
- Date: 2026-12-30
- Superseded in part by: ADR 0054 (only the languages of the factory itself)
- Amends: ADR 0014 (the checks gate and its attempts), ADR 0038 (projects declare their tools),
  ADR 0043 (gate results as files)

## Context

The commands that check a change were a setting of the repository. "Find checks" guessed them from
Makefile targets and scripts, and the user could edit them. That was a second source of truth beside
the project's own files, asked the user about technology, and left it to chance how much a command
reported. A guessed `make test` says nothing about which tests ran.

Every failed round also counted as an attempt, so a run that repaired 40 findings step by step
stopped as early as one that went in circles.

## Decision

- **OpenFactory knows common languages:** Python, Go, JavaScript and TypeScript, Rust, Java and
  Kotlin (Maven, Gradle), .NET, C and C++ (CMake), and ROS 2. Each is one module in
  `openfactory/languages/` that reads a project's own files and answers with the commands to
  install, judge, and test it.
- **The project's files are the only source.** `openfactory.yaml` names the apps, and the closest
  project file at or above an app's path says what builds it. A linter or type checker runs when the
  project declares it. Nothing is stored, so the commands always match the commit they check.
- **Nobody configures commands.** The settings, `checks:` in `openfactory.yaml`,
  `OPENFACTORY_CHECKS`, "Find checks", and the preparation command are gone.
- **Tests report in one format.** Every language's tests leave JUnit XML, or a format that
  OpenFactory translates to it. The gate counts the tests and keeps the file beside the output.
- **Tools stay declared in `mise.toml`** as ADR 0038 says. Only what turns results into JUnit and is
  no part of any project, gotestsum and cargo-nextest, is in the checks image.
- **An attempt is a round without progress.** A failed gate round counts only when it has at least as
  many problems as the best round of the same gate in this run.

## Consequences

- An app in no known language is not checked; the run says so. A new language is one more module.
- A project that declares no linter gets none. The quality gate judges it all the same.
- Steps outside these conventions, such as a script that only a Makefile calls, no longer run. They
  belong in the project's tests.
- The number of rounds has no fixed limit any more, but it is finite: every uncounted round has fewer
  problems than all before it.
- Test results in one format make statistics across runs and projects possible later.
