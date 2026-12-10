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
- Sandbox joins an `internal` Docker network whose only other member is LiteLLM → no internet or
  host egress.
- OpenCode permissions explicitly deny `external_directory`, `.git/**`, factory config, pushes,
  and network tools (defense in depth).

**Git**
- Clone **per job** into the workspace rather than a `git worktree`. A worktree's `.git` points into
  the parent repo, which conflicts with workspace-only isolation.
- The backend keeps a token-bearing mirror. Jobs clone from it **without credentials**, so
  `.git/config` never contains a token.
- After the job, the backend fetches the commit from the workspace and pushes; the sandbox never
  holds a GitHub token. PR creation happens in the backend.

## Consequences

- Strong isolation boundary and no credential exposure to the agent.
- Slightly slower than worktrees; acceptable for one-job-at-a-time.
- Requires the backend to access the Docker socket (trusted control plane only).
