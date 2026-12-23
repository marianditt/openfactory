# ADR 0014 — Persistent agent sessions and the static-checks gate

- Status: Accepted; the one-session-per-run half is superseded by
  [ADR 0028](0028-per-agent-views-sessions-and-clarify-routing.md) — sessions are now
  one per (run, agent), so relay roles never share a conversation; the gate's
  mechanics are unchanged. Amended by
  [ADR 0029](0029-orchestrator-routing-and-brief-relay.md): `OPENFACTORY_ESCALATION_THRESHOLD`
  is now `OPENFACTORY_ATTEMPTS`, shared by gates, reviewer rejections, and rebase conflicts;
  the escalation default is 3
- Date: 2026-12-12

## Context

Every `opencode run` started a new session in a throwaway container, so the agent lost its
context whenever the graph left the coding node — after a clarification, and again for every
check/fix round. Keeping a container alive instead would hold resources while the run idles on
a human interrupt and would be lost on a backend restart.

Nothing in the pipeline verified the change either. The agent was merely *prompted* to run
tests, and the sandbox does not necessarily provide the project's toolchain, so agents burned
tokens trying to run checks they could not run. Broken code could reach `commit` and `publish`.

## Decision

**Sessions live on disk, not in memory.** Each run owns a per-instance directory
(`data/agents/<run>/`): `session/` is the OpenCode session store, mounted into a fresh sandbox
container on every `send` (`opencode run --session <id>` continues the session; the backend mints
the id upfront). `meta.json` beside it stays backend-private and carries the per-instance
LiteLLM key. The LangGraph state holds only a small handle
(`{instance_id, session_id, attempts}`), so restarts, interrupts, and idle waits are harmless:

> **Update (2026-12-13):** the session mount targets `/opencode-session` with
> `XDG_DATA_HOME=/opencode-session`, not `~/.local/share/opencode`. Docker pre-creates
> bind-mount parents as root, which left `~/.local` root-owned inside the container and broke
> OpenCode's own `~/.local/state` writes (`EACCES`). The XDG indirection at a top-level path
> keeps `$HOME` a plain tmpfs.

- `open` creates the directory and mints the key, or reattaches when it already exists.
- `send` classifies each outcome as done / question / failed / rate-limited; rate limits retry
  with backoff, and a rejected key is re-minted once.
- `close` revokes the key and deletes the directory: called by the graph's final node on
  success, by the runner on failure or cancellation, and by a startup reconciler for leftovers.
  The reconciler also force-removes stray containers, which are findable because every launched
  container now carries `openfactory.managed` labels.

**Static checks run in the graph, in a gate container.** Two gates follow the single commit and
its rebase:

- `checks` (precommit) runs on the rebased commit — lint, format, typecheck.
- `tests` (prepush) runs after `checks` on the same commit — heavyweight suites.

A failing report is sent back into the same session with fix instructions — this is what session
persistence is *for*. After `OPENFACTORY_ESCALATION_THRESHOLD` failed gate rounds (default 1) an
`escalation` node pauses on a `graph_decision` interrupt and the human decides: **continue** or
**cancel** (cancelling ends the run as `cancelled`). Gate
containers use the same hardened sandbox image (workspace mounted, no key, no egress), so the
toolchain must be baked into the image.

> **Update (2026-12-19):** the default threshold is **3** again, not 1 — a single
> failing gate round no longer escalates; the agent gets three unresolved
> failures to fix the gates before the human is asked to continue or cancel.
> `OPENFACTORY_ESCALATION_THRESHOLD` still overrides it.

> **Update (2026-12-16):** the gate has its own sandbox now — a toolchain image
> on an egress-enabled network, with Docker-in-docker for e2e suites
> ([ADR 0023](0023-separate-agent-and-checks-sandboxes.md)). "No egress" above
> described the interim period in reverse: egress became a gate requirement
> (dependency installs), and the split gave the *agent* its no-egress network
> back while the gate kept the toolchain baked into its image.

> **Update (2026-12-14):** a non-empty gate no longer opens on the tree the agent happened to
> leave behind. It first completes a rebase onto the latest selected base — the provider refreshes
> its mirror, the run's git dir fetches from it (no credential reaches the workspace), committed
> work is replayed, and staged, unstaged, and untracked work is snapshotted aside and restored
> exactly when the move lands. A stopped rebase is resolved through the same persistent session:
> the implementer edits the conflicted files, the backend stages and continues the rebase,
> autonomously and bounded by `OPENFACTORY_CHECKS_ATTEMPTS` conflict rounds per rebase — never by
> pausing the run, which instead fails with the stopped rebase preserved in the workspace. A
> landed move refreshes the recorded base, and the move that rewrote the run commit replaces
> the stale head. **Update:** the move now happens once after `commit` on a clean tree, before
> both gates, so the normal path no longer exercises the WIP snapshot; conflict resolution and
> crash-resumable half-moves are retained for the move itself. The full contract is
> [ADR 0021](0021-pre-gate-rebase-and-conflict-ownership.md).

Checks are configured by name, human input first: the simple
`OPENFACTORY_STATIC_CHECK_COMMAND`, the manifest's `checks:` list (multi-language, staged), and
opt-in per-repo auto-discovery (ruff, make targets, npm scripts, pytest). Nothing configured —
the default — executes nothing, so the gate never surprises a deployment.

## Consequences

- A resumed run answers with full conversation context; fix rounds are cheap because the agent
  already knows the task.
- Backend restarts are safe: sessions of resumable runs (`needs_input`) are kept and reattached;
  everything else is closed at startup, and stray containers cannot accumulate.
- The session store is a second bind mount into the sandbox; it contains only the run's own
  conversation, and the key file is never mounted. The git dir remains outside every mount.
- The gate image is the deployment's responsibility: commands must not need network egress.
  `bash -lc` gives repo commands a normal PATH.
  **Update (2026-12-16):** superseded by
  [ADR 0023](0023-separate-agent-and-checks-sandboxes.md) — the gate network
  now *provides* egress (dependency installs, dind pulls), the gate image
  ships the full toolchain, and `bash -lc`'s PATH reset is asserted at image
  build time.
- The graph re-runs `commit` when a gate failure is fixed, amending the run's single commit —
  a deliberate exception to "never repeat side effects on resume", since each re-entry is a new
  amend of the same commit rather than a repeated one.
- A run with configured checks pays one mirror refresh and fetch after commit, before both gates;
  with nothing configured the move and the gates are skipped entirely.
