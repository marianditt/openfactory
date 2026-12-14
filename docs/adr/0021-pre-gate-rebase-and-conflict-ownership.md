# ADR 0021 — Pre-gate rebasing and conflict ownership

- Status: Accepted
- Date: 2026-12-14

## Context

A run begins from a snapshot: `prepare` clones the workspace from the backend's mirror at the
moment the run starts. Upstream does not freeze while the agent works — a coding round, a
clarification wait, a fix loop can each outlast the base. Checking the stale tree wastes the
gate: the agent fixes findings against a base nobody will review, and a PR pushed from it
arrives already behind, wearing conflicts the run could have resolved itself.

Rebasing only right before the push is too late for the same reason: the prepush gate would
judge the same stale tree the precommit gate did, and the first time the agent saw a conflict
would be after it believed the work was done. The move has to happen inside the gates, before
any check runs — every non-empty one, first rounds and fix rounds alike.

Two constraints shape the mechanics:

- The agent is untrusted and sandboxed: no `.git` in the workspace, no credentials, no network
  beyond the model gateway (ADR 0002, ADR 0009). Every git operation — mirror refresh, fetch,
  rebase, continue, commit, push — must stay on the backend side of that boundary.
- A rebase can stop, and a stopped rebase is *workspace state*. Parking the run on a human
  interrupt mid-move would strand a half-moved tree across backend restarts and turn every
  upstream merge race into a human chore — the opposite of what the factory is for.

The run may also still hold uncommitted work when a gate runs (precommit rounds happen before
`commit`), so the move must carry staged, unstaged, and untracked files without ever inventing
a temporary WIP commit on the branch.

## Decision

- **Every non-empty gate opens with the move.** The `checks` (precommit) and `verify` (prepush)
  nodes first complete a rebase onto the latest selected base — first rounds and fix rounds
  alike — and no check runs before the move lands. A stage with nothing configured skips the
  move entirely: the checks are what the move is for.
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
  conflicts, bounded by `OPENFACTORY_CHECKS_ATTEMPTS` sends per rebase — its own budget,
  separate from the gate's fix-attempt budget. A question, an agent error, or an exhausted
  bound fails the run with the latest report, leaving the stopped rebase in the workspace with
  both sides intact for inspection. The cockpit is never interrupted mid-move; human input
  remains only at the gate pause, for failing checks after the move has landed.
- **Nothing recorded points at dead commits.** A landed move refreshes the run's `base_sha`; a
  prepush move that rewrote the run commit replaces the stale `commit_sha` and recomputes the
  changed-file list. The diff the cockpit shows and the metadata in the database always
  describe commits that exist.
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
- Every non-empty gate costs a mirror refresh and a fetch before its checks; acceptable while
  one run executes at a time, and skipped stages pay nothing.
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
