# ADR 0034 — Agents mount their view, not the workspace

- Status: Accepted
- Date: 2026-12-26
- Superseded in part by: ADR 0051 (a second attempt after every broken rule)
- Amends: ADR 0028 (per-agent views, sessions, and clarify routing), ADR 0033 (the run dossier)

## Context

The information barrier says the implementer never sees the tests. It was
enforced by OpenCode permission rules over a container that mounted the
whole workspace. Running the published agent image against a scripted model
showed that the rules did not hold:

- `read` on a declared test path was denied, but `grep` returned the
  contents of the hidden tests and `glob` listed them.
- A symlink in the repository led `read` and `grep` out of the workspace.
- The rules started from "allow everything", so tools nobody had thought of
  were available, among them `execute`, `subagent`, and `skill`.

Two related defects came from the same shared directory. The factory wrote
its own `AGENTS.md`, `opencode.json`, and `.opencode/` into the workspace,
which replaced a repository's files of the same name; git's exclude list
does not cover tracked files, so the replacement was committed. And the
backend followed repository symlinks when it listed the README and when it
took the before/after snapshot of a round.

## Decision

**What a role may not see is absent from its container.** Every send builds
the role's view as a fresh directory, `<agents_dir>/<run>/<agent>/view`, and
mounts that at `/workspace`. The workspace itself is never mounted into an
agent container. This holds for every role; there is no "full view" shortcut.

- The view holds the files the role's globs select. The manifest is included
  only for roles that nothing is hidden from. A symlink is recreated as a
  link if it resolves inside the workspace and left out otherwise.
- The agent bundle is written into the view only. The repository's own files
  of the same name are neither shown to the agent nor changed.
- The dossier stays in the workspace. The shared prompt and the role's own
  directory are copied into the view, and only `memory.md` comes back.
- After the send, including a failed one, every other change is merged into
  the workspace. The graph's before/after diff stays the one place that
  judges a change against the role's view. The merge itself refuses, before
  applying anything, a link the round created and any path that would leave
  the workspace.
- A manifest that no longer parses fails a delegate's round, because the
  barrier cannot be derived from it. The read-only roles carry on, so the
  orchestrator can still route the repair.

**Permissions are an allow-list.** Everything is denied, then `read`,
`glob`, and `grep` are allowed, plus `edit` and the bulk file tool for the
two writing roles. A tool added by a later OpenCode release stays denied.

## Consequences

- The barrier no longer depends on how an agent's tools interpret rules, so
  it holds for any agent runtime.
- Each send copies the role's files. The cost grows with the size of the
  repository's checked-out files, not its history.
- OpenCode still offers `opencode_worktree_remove`, whatever the permissions
  or tool settings say. It only removes git worktrees, and a view contains no
  git metadata, so it has nothing to act on.
