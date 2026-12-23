# ADR 0021 — Pre-gate rebasing and conflict ownership

- Status: Accepted
- Date: 2026-12-14
- Update (2026-12-17): the move now runs **once after `commit`**, before both QA gates
  (`checks` then `tests`), so it operates on a clean tree. The conflict mechanics below
  are unchanged; only their position in the graph moved.
- Amended by [ADR 0029](0029-orchestrator-routing-and-brief-relay.md): conflict resolution
  is delegated by `orchestrate` (raw reports reach only the orchestrator and human), and
  conflicts spend one attempt on the shared `OPENFACTORY_ATTEMPTS` counter, so they can
  escalate with origin `conflicts` instead of failing outright.

## Context

A run begins from a snapshot: `prepare` clones the workspace from the backend's mirror at the
moment the run starts. Upstream does not freeze while the agent works — a coding round, a
clarification wait, a fix loop can each outlast the base. Checking the stale tree wastes the
gate: the agent fixes findings against a base nobody will review, and a PR pushed from it
arrives already behind, wearing conflicts the run could have resolved itself.

Rebasing only right before the push is too late for the same reason: the later gate would
judge the same stale tree the earlier one did, and the first time the agent saw a conflict
would be after it believed the work was done. The move has to happen before any check runs —
after `commit`, once per round, ahead of both gates.

Two constraints shape the mechanics:

- The agent is untrusted and sandboxed: no `.git` in the workspace, no credentials, no network
  beyond the model gateway (ADR 0002, ADR 0009). Every git operation — mirror refresh, fetch,
  rebase, continue, commit, push — must stay on the backend side of that boundary.
- A rebase can stop, and a stopped rebase is *workspace state*. Parking the run on a human
  interrupt mid-move would strand a half-moved tree across backend restarts and turn every
  upstream merge race into a human chore — the opposite of what the factory is for.

The move must also tolerate a workspace holding uncommitted work — a property retained from
the earlier pre-commit design even though the graph now commits first — without ever inventing
a temporary WIP commit on the branch.

## Decision

- **One move per round, before both gates.** `rebase` runs immediately after `commit` and
  completes a rebase onto the latest selected base — first rounds and fix rounds alike — so
  `checks` and `tests` judge the same rebased commit. With no checks configured at either
  stage, the move is skipped: the checks are what the move is for.
- **The base is selected, not assumed.** `prepare` records the branch it checked out (the
  configured `OPENFACTORY_REPO_DEFAULT_BRANCH`, else the remote's default branch) per run, and
  every rebase targets that branch's fetched tip — never a hardcoded `main`.
- **The base is fresh, fetched without credentials.** The provider refreshes the backend-owned
  mirror with the PAT, then the run's git dir — outside the sandbox mount — fetches from that
  local mirror. The workspace's origin never gains a token or a network remote.
- **All work moves, committed or not.** Committed work is replayed. Staged, unstaged, and
  untracked work is snapshotted aside — a stash ref in the backend-owned git dir, never a
  commit on the branch — and restored with its exact committed-versus-dirty shape when the
  move lands (staged files stay staged, untracked ones untracked). No temporary WIP commit
  exists at any point.
- **The agent owns the conflict; the backend owns the rebase.** A stopped rebase is reported,
  never raised: the workspace files already carry both sides of every conflict, and the report
  (base branch and sha, head, the conflicted paths, the mover's message) is sent into the same
  persistent session that wrote the code, as a `<rebase_conflict>` round. The implementer
  resolves by *editing files alone*; the backend then validates the resolutions (a conflicted
  path must be gone or carry no whole conflict hunk), stages them on the agent's behalf, and
  continues the rebase with the editor pointed at `true`.
- **Conflict rounds are autonomous and bounded.** The loop repeats while the move reports new
  conflicts, bounded by `OPENFACTORY_CHECKS_ATTEMPTS` sends per rebase. Conflicts are passed
  straight back to the agent: they never count as failed gate rounds and never escalate. A
  question, an agent error, or an exhausted bound fails the run with the latest report, leaving
  the stopped rebase in the workspace with both sides intact for inspection. The cockpit is
  never interrupted mid-move; human input remains only at escalation, for failing gates after
  the move has landed.
- **Nothing recorded points at dead commits.** A landed move refreshes the run's `base_sha`;
  since it runs after `commit`, it also replaces the stale `commit_sha` with the rewritten head
  and recomputes the changed-file list. The diff the cockpit shows and the metadata in the
  database always describe commits that exist.
- **A half-finished move is resumed, never restarted over.** A stopped rebase and a pending
  restoration both live in the backend-owned git dir, and the uncommitted-work snapshot is
  found by its message. A restarted backend — or a re-entered gate — reports the operation in
  flight and continues it; a restoration failure that marks nothing keeps the snapshot in
  place, so no work is ever lost.
- **Providers without an upstream say so.** The directory provider answers `noop` — the copied
  tree *is* the base — instead of pretending to move.

## Consequences

- Checks always judge the work as it would land on the fresh tip, and a PR opens on top of the
  latest base instead of a stale one.
- Each round with configured checks costs one mirror refresh and fetch before both gates;
  acceptable while one run executes at a time, and a run with no checks pays nothing.
- Conflict resolution is part of the implementer's contract, spelled out in its injected
  skill: a `<rebase_conflict>` report is a distinct, autonomous round — no staging, no
  `git rebase --continue`, no questions.
- The same persistent session (ADR 0014) is what makes bounded conflict rounds cheap: the
  implementer already knows the task and its own edits when the conflict arrives.
- A badly diverged base can burn the conflict budget and fail the run autonomously — by
  design; the preserved workspace and the run's error carry everything a human needs to take
  over manually.
- `base_sha` and `commit_sha` are live metadata, refreshed by the graph as the run
  progresses, rather than a record of what `prepare` and `commit` once did.
