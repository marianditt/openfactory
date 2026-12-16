# ADR 0002 — Sandbox OpenCode; clone per job; backend owns git credentials

- Status: Accepted
- Date: 2026-12-10

## Context

Headless OpenCode executes model-directed shell/edit actions. It must not reach outside its
workspace, read the user's environment/secrets, or hold credentials that could exfiltrate code or
push to remotes. We also want cheap per-job isolation and a clean audit trail.

## Decision

**Isolation**
- One container per job via Docker, launched by the backend.
- Workspace-only bind mount; read-only root; tmpfs for `/tmp` and `$HOME`; non-root user;
  `--cap-drop ALL`, `no-new-privileges`, pids/memory/CPU limits, wall-clock timeout.
- Clean environment: explicit allowlist of variables only.
- Sandbox joins an `internal` Docker network whose only other member is the gateway → no internet or
  host egress.
- OpenCode permissions explicitly deny `external_directory`, `.git/**`, factory config, pushes,
  network tools, and — since the sandbox split — `shell` entirely (defense in depth).

**Git**
- Clone **per job** into the workspace rather than a `git worktree`. A worktree's `.git` points into
  the parent repo, which conflicts with workspace-only isolation.
- The backend keeps a token-bearing mirror. Jobs clone from it **without credentials**, so
  `.git/config` never contains a token.
- After the job, the backend fetches the commit from the workspace and pushes; the sandbox never
  holds a GitHub token. PR creation happens in the backend.
  **Update (2026-12-12):** the clone now uses `--separate-git-dir` with the git dir stored under
  `.openfactory/data/gitdirs/<run>.git`, outside the bind mount, and no `.git` pointer remains in
  the workspace. The agent can edit files but can never reach repo metadata — a compromised agent
  cannot rewrite `.git/config` or hooks that the backend would later execute as root. The backend
  addresses every workspace repo with explicit `--git-dir`/`--work-tree`, so nothing inside the
  agent-owned tree can redirect it, and each invocation passes `safe.directory` because the
  workspace is chowned to the agent uid.
- **Update (2026-12-16):** the agent sandbox is now one of two profiles
  ([ADR 0023](0023-separate-agent-and-checks-sandboxes.md)): the agent keeps
  this isolation exactly (a minimal distroless image, an internal network,
  no shell), while the static-checks gate moved to its own toolchain image on
  an egress-enabled network. The `internal` network this ADR designed is the
  agent network again; the egress compromise of the interim single-sandbox
  period is gone.

## Consequences

- Strong isolation boundary and no credential exposure to the agent.
- Slightly slower than worktrees; acceptable for one-job-at-a-time.
- Requires the backend to access the Docker socket (trusted control plane only).
