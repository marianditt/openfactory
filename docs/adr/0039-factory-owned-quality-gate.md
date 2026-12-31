# ADR 0039: A factory-owned quality gate

- Status: accepted
- Date: 2026-12-28
- Superseded in part by: ADR 0054 (complexity only in the factory's own languages)
- Amends: ADR 0021 (the rebase before the gates)

## Context

Between lint and tests nothing judged complexity or duplication, so weaknesses accumulated and
code drifted. The project's own checks cannot do this: they differ per project, and the agents can
loosen them.

## Decision

- **A `quality` phase between `checks` and `tests`,** for every run with repository changes,
  including verification-only resumes and projects without checks. The rebase therefore always
  runs.
- **Factory limits, not configurable:** Lizard (cyclomatic complexity at most 10, at most 50
  non-comment lines and 5 parameters per function) and jscpd (no duplicated block of 50 tokens or
  more; comments, blanks, and newlines are not tokens). Lizard reads the languages it knows, jscpd
  the formats it knows. No SonarQube server and no third-party rule set.
- **The whole project is judged,** test files and untouched code included.
- **Tests and source are scanned apart,** each as the view of the role that writes it (ADR 0027).
  They are developed independently, so what they repeat of each other is intended; sharing it would
  tie the tests to the code they are to falsify. One scan with the mixed pairs dropped is not
  enough: jscpd does not report every pair of three equal blocks, so a source file can hide that
  two tests repeat each other. It remains one phase, one result, and one attempt, and a scan that
  cannot run makes the whole gate unavailable. Sharing code within the source, such as between two
  services or layers, or among the tests, remains the fix for a duplicate there.
- **Full paths only.** Every finding names its file by the full path from the workspace root, and
  the gate refuses a scanner's answer that does not. The orchestrator passes the paths on unchanged.
- **An image of its own.** `openfactory-quality` is built with the release and pinned to it. It
  uses nothing of the project's tools, setup, or checks.
- **Pinned by checksum.** Lizard 1.26.2, jscpd 4.0.5, and every package they need are locked in
  `src/backend/analyzers`: `requirements.txt` (SHA-256, `pip --require-hashes`) and
  `package-lock.json` (npm's SHA-512 integrity, `npm ci`). A file that does not
  match fails the image build. No package's install script runs.
- **Opengrep is pinned by version alone.** Release 1.11.5 runs the source rules
  ([source rules](../source-rules.md)). The human decided against a checksum for it. A file that
  Opengrep parses only in part makes the gate unavailable.
- **Isolation.** The analyzers get a throwaway copy of the tracked and non-ignored files, and no
  network.
- **Nothing in the project silences them.** The factory writes all analyzer configuration and runs
  the analyzers outside the project's directory. In the copy, suppression markers are defused and
  `.gitignore` files removed.
- **One finding format** (analyzer, rule, file, line, code, message, fix), so later
  analyzers join the same report. A duplicate yields a finding for each of its two places, and each
  names the other: both are in the same role's view.
- **Failures are the other gates' failures:** the shared attempt counter, then escalation. An
  analyzer that cannot run or gives unreadable output never passes; the human gets it, uncounted,
  as an escalation with origin `unavailable`.
- **Reports.** The orchestrator gets a bounded report with one section per delegate role, so no
  test path or source content crosses views. The full report is stored with the run and
  downloadable.

## Consequences

- The first run on an existing codebase may report many findings. All are in scope.
- There are no exceptions yet; humans granting them is a later step.
- An update of Lizard or jscpd needs new checksums, and with them network access that the agents do
  not have (Opengrep needs only its new version): `npm install --package-lock-only --ignore-scripts` in `src/backend/analyzers` writes the lock file, and
  PyPI lists the SHA-256 of each wheel. The versions in `mise.toml` follow.
- Lizard's parsers decide what the gate can see. Version 1.17.31 lost track of functions in
  TypeScript: it skipped some, and reported code outside functions as one at line 0. An update
  therefore has to pass the scanner's tests, which run the real analyzers.
