# ADR 0025 — Selecting a GitHub issue as a dispatch entry point

- Status: Accepted
- Date: 2026-12-19

## Context

A run could already begin two ways: a typed prompt in the cockpit composer, and — for a
run the human cancelled at the escalation decision — a verification-only resume
(ADR 0024). GitHub issues were only half-connected to that world: the composer carried a
"connector context" toggle where a human could paste a repository and an issue reference,
and the workflow appended the issue's text to the repository context *best-effort* — a
GitHub failure was swallowed, a non-numeric reference silently ignored. The agent received
a diluted prompt, nothing tied the resulting PR back to the issue, and whether the PR
closed the issue was left to whatever the agent happened to write.

The agent has no GitHub access by design (ADR 0002, ADR 0009): the token lives in the
backend alone. So any issue integration must be backend-side, and anything the run does
with the issue must be workflow behavior the agent cannot decide away.

## Decision

The connector-context toggle is removed. Selecting an issue becomes the **third dispatch
entry point**, and the workflow — never the agent — owns everything GitHub about it:

- **The picker lists; the workflow pulls.** A new `GET /api/issues` returns the connected
  repository's open issues, title-grade (number, title, url, labels) — the content is
  deliberately not part of a listing. Providers advertise `supports_issue_listing`
  (GitHub: yes; directory/fixture: no, answered `409`). GitHub's issues endpoint also
  returns pull requests; those are filtered out — a PR is not an issue to pick.
- **`RunCreate.issue` means "the issue this run resolves."** The dispatch the picker sends
  is a short label task (`Issue #12: Stream the report API`) plus the issue reference; the
  reference must name a number (`#123`, `123`, or an issue URL — one shared narrowing), and
  the plan workflow refuses it (`400`): its input is the idea itself.
- **The issue's content is the prompt.** `prepare` pulls it through the provider with the
  backend-owned token and parks it in `issue_text`; `code` sends *that*, not the label
  task, as the agent prompt. Only text crosses toward the sandboxed session. The pull is
  strict — an unresolvable reference or unreachable GitHub fails the run instead of
  quietly downgrading it to the label. The label task stays the run's display name and the
  commit/PR title source, so those stay short and sane.
- **The merge closes the issue, statically.** The PR body is workflow-written, never
  agent-authored, and an issue-driven run's body carries `Closes #<n>`. Merging the PR is
  therefore what closes the issue; no agent choice can drop the link.

## Consequences

- The three entry points share one graph: the prompt differs (`task` vs `issue_text`),
  nothing else does — clarify, fix rounds, gates, review, and the verification resume all
  behave identically for an issue-driven run.
- The old lenient `issue_context` (append, swallow errors) is gone from both workflows;
  the plan workflow no longer touches issues at dispatch at all.
- The run detail's `issue` chip names the selected issue; a retry copies it, so a failed
  issue-driven run retries as issue-driven.
- `GitHubClient` gained list-shaped request handling (`_request_many`) for the listing;
  every other call keeps its dict-shaped strictness.
