# ADR 0037: One home per gate round, and broken setups go to the user

- Status: accepted
- Date: 2026-12-27
- Amends: ADR 0023 (toolchain vs dependencies)
- Amended by: ADR 0038, which replaces "Compare before blaming"

## Context

The gate's containers got an empty, noexec tmpfs as `$HOME`, each its own. ADR 0023 concluded
that every tool must ship in the image. But package managers download runtimes into the home
when a project needs another version: `uv` a Python, Go a toolchain. For a project that needs
Python 3.13 on an image with 3.11, setup failed with "Permission denied", in every run.

That failure then went to the agents as if their code were wrong. They cannot fix the
environment, so they spent rounds and allowance on workarounds in the repository.

## Decision

- **One home per round.** The round's directory holds the workspace copy and a home. Every
  container of the round mounts both, and both are deleted with it. Programs may run from the
  home. That gives the gate nothing new: `/workspace` and `/tmp` already allow it.
- **Compare before blaming.** When setup or the Docker sidecar fails, the gate prepares the base
  commit's files the same way. If that works, the change broke it, and it is a failed gate. If it
  fails too, the run asks the user at once, uncounted, with the escalation origin `setup`.
- The user can try again (through the rebase, so a repair on the main branch counts), hand the
  problem to the agents, or cancel.

## Consequences

- Projects that need a newer Python or Go than the image's work without configuration.
- Runtimes are downloaded once per round. A cache across rounds is not part of this decision.
- A failed setup costs a second setup run. A successful one costs nothing extra.
- A download that fails only once looks like a broken change, and costs one attempt.
- A custom `RepoProvider` must implement `export_tree`.
