# ADR 0020 — The plan workflow: an interviewing planner and a pluggable issue tracker

- Status: Accepted
- Date: 2026-12-13

## Context

The factory turned one kind of request into one kind of output: a coding task into a
reviewed, merged pull request. But the natural front half of that pipeline — "I have a
feature idea, break it into work" — had no home. Planning work by hand in GitHub issues
duplicates what an agent does well: reading the repository, spotting what is ambiguous,
drafting well-scoped issues — and what a human does better: knowing the intent behind the
idea.

Two design constraints shaped the result. First, planning is *interactive by nature*: a
breakdown built on implicit assumptions is worse than no breakdown, so the human must be
interviewable and able to veto the proposal before anything is filed. Second, "where work
is tracked" is a deployment fact, not a factory fact: GitHub today, Jira or Azure DevOps
tomorrow, and the graph must not care which.

## Decision

- **A run declares its workflow.** `RunCreate.workflow` is `implement` (default) or `plan`;
  the column lands on `runs` and the worker dispatches on it — `run.workflow` selects the
  compiled graph, and with it the agent role, the phases, and the side effects. Both graphs
  share one state schema, one checkpointer, and one pause/resume contract, so the runner,
  the interrupt machinery, and cancellation stay workflow-agnostic.
- **The planner is a second agent, not a mode of the first.** It owns the `plan` workflow's
  session, rides its own gateway alias (`factory/planner`) behind a cheap-but-effective
  default model (haiku/mini class), follows the same per-agent model override and operator
  skill as the implementer, and never writes code: read the repository for context, ask, or
  draft.
- **The interview is a loop, closed from both sides.** Each round the planner either asks
  exactly one focused question (`agent_question`, free text back into the same session) or
  proposes a breakdown. The proposal is confirmed through a button-only `graph_decision`
  (`File the issues` / `Keep refining`, per ADR 0019 — nothing destructive). Refusing asks
  for revision feedback and re-enters the interview, so filing happens strictly after the
  human confirmed — a resume can never re-file, and an unrecognized decision value degrades
  to the non-destructive branch.
- **Issues are filed through a connector, not a client.** The graph depends on the
  `IssueTracker` protocol (`create_issue` per draft, registered by name, selected with
  `OPENFACTORY_ISSUE_TRACKER`); GitHub is the built-in implementation. A Jira-style tracker
  is a new connector module, not a graph change.
- **Drafts are validated before they leave the agent.** The result protocol carries
  `issues: [{title, cluster, body}]`; only shaped drafts survive, each must be small,
  self-contained, and as brief as possible without losing information the implementer will
  need, and the tracker body keeps the cluster label even when the tracker has no native
  grouping.
- **The links are the artifact.** A plan run's success is measured in filed issues: each
  `issue.created` event records one, the run's `issue_links` column carries them in filing
  order, and a partial filing failure persists what did land before failing the run — the
  human must see exactly which issues exist now.
- **Tracker-native labels are best-effort.** The goal title is a grouping key, not a valid
  GitHub label by construction: names over 50 characters are derived into a readable prefix
  plus a short stable hash, and a label that still cannot be created never blocks filing —
  the issue lands without it and an `issue.label_warning` event says why.

## Consequences

- The cockpit composes either workflow (implement/plan), renders workflow-specific phase
  graphs, shows the filed issues with their clusters, and treats `run.issues` as the plan
  counterpart of `artifact.updated`.
- The virtual-key scope covers both agents' aliases (`coder`, `planner`), and the LiteLLM
  bootstrap config binds the `planner` alias like the coder's.
- Manifests written before the planner load with its default entry, so `up` renders its
  skill and the cockpit lists it without operator action.
- `openfactory doctor` verifies the planner's alias binding too, because a broken binding
  would otherwise surface only on the first plan run.
- The planner model is configurable like the implementer's: per-agent database override
  (`PUT /api/agents/planner/model`), connector presets (Go pins the planner to a Go-side
  model, since Go lacks Claude models), and `OPENFACTORY_PLANNER_MODEL` /
  `OPENFACTORY_ZEN_PLANNER_MODEL` / `OPENFACTORY_OPENAI_PLANNER_MODEL` in the environment.
- Later trackers may group natively (Jira epics, Azure parent work items); the protocol's
  `cluster` parameter is the seam, and the run's `issue_links` keeps the grouping either
  way.
