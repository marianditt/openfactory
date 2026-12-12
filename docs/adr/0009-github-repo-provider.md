# ADR 0009 — GitHub repository provider and the token boundary

- Status: Accepted
- Date: 2026-12-10

## Context

Milestone 1 must turn a real GitHub issue into a pull request. The agent is untrusted and must
never receive a GitHub token, yet the backend needs the token to clone, push, open the PR, and
merge it. The cockpit must remain the only place where a human approves the merge.

## Decision

- A `RepoProvider` protocol owns where code comes from and where commits go. `fixture` is the
  no-network provider; `github` is the real one. Providers that support pull requests advertise
  `supports_pull_requests = True`.
- The backend keeps a **bare mirror** per repository under `.openfactory/data/mirrors`. It refreshes the mirror
  with the PAT and clones each job from the mirror over a local path. The job workspace's `origin`
  is the mirror, so `.git/config` never contains a token or a network remote.
- Git authentication is passed **per command** as
  `-c http.extraHeader=Authorization: Basic …`. It is not written to `.git/config`, remotes, or the
  workspace. Logs redact the header value.
- The backend creates a branch named `openfactory/<run-slug>`, commits, and pushes to GitHub only
  after the agent has finished. It then opens the PR through the REST API.
- Issue context is fetched by the backend (`GET /repos/{owner}/{name}/issues/{n}`) and injected
  into the planner prompt. Links and `#123` references are accepted.
- When `OPENFACTORY_PR_REVIEW=1`, the graph raises a `pr_review` interrupt after publishing.
  Approving resumes the graph and merges; leaving it open ends the run with the PR still open.
  The cockpit can re-sync PR state from GitHub at any time.
- Only `github.com` references are accepted in M1 (`owner/name`, HTTPS, and `git@` forms). GitHub
  Enterprise and other forges can plug in through the provider registry later.

## Consequences

- The token exists only in the backend container and backend-owned mirror.
- A fresh clone per job still works with workspace-only isolation; a `git worktree` would not.
- The mirror costs disk and adds a refresh step, acceptable for one job at a time.
- Re-running a published run can collide with an existing branch/PR; M1 surfaces the provider error
  instead of force-pushing.
- `pr_review` is the first interrupt that gates an external side effect (merge), so side effects
  before the interrupt are never repeated on resume.
