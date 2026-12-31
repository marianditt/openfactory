# ADR 0054: OpenFactory knows only the languages it is written in

- Status: Accepted
- Date: 2026-12-31
- Supersedes in part: ADR 0044 (the known languages), ADR 0039 (the files that Lizard reads)

## Context

OpenFactory had modules for Rust, Java, Kotlin, .NET, C, C++, and ROS 2. No project used them, so nothing
showed whether they work, and every new rule or format would have to cover them too.

## Decision

- OpenFactory knows Python, Go, JavaScript, and TypeScript: the languages it is written in, and therefore
  checks on every run of its own.
- This holds for the commands, the formats of findings and test results, and the limits on complexity. The
  search for duplicates reads every format that jscpd knows.
- A language is added when a project needs it.

## Consequences

- An app in another language is not checked, and the run says so. Its functions are not measured.
- The checks image no longer contains cargo-nextest.
