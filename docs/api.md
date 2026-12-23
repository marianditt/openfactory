# API contract

Base URL: `/api`. JSON in/out unless noted. The cockpit is the only client.

## Models

### Run

```jsonc
{
  "id": "run_...",
  "status": "queued|running|needs_input|succeeded|failed|cancelled",
  "task": "string",
  "workflow": "implement|plan",
  "repo": "string|null",
  "issue": "string|null",
  "issue_links": [
    { "title": "Add the report module", "url": "https://github.com/…", "number": 41, "label": "Reporting for the demo app" }
  ],
  "branch": "string|null",
  "commit_sha": "string|null",
  "base_sha": "string|null",
  "plan": "string|null",
  "summary": "string|null",
  "error": "string|null",
  "pr_url": "string|null",
  "pr_number": 12,
  "pr_state": "open|merged|closed|null",
  "merged_sha": "string|null",
  "awaiting_interrupt_id": "string|null",
  "cancel_requested": false,
  "created_at": "ISO-8601",
  "updated_at": "ISO-8601",
  "started_at": "ISO-8601|null",
  "finished_at": "ISO-8601|null"
}
```

`workflow` selects the graph a run executes: `implement` (default) is the coding pipeline;
`plan` is the interview-and-file-issues workflow. `issue_links` is the issues a plan run filed
on the work tracker, in filing order — empty for implement runs.

`issue` marks an **issue-driven** implement run — one dispatched from the cockpit's issue
picker rather than a typed prompt. The workflow (never the agent) pulls the issue's content
and uses it as the agent prompt; the PR the run publishes statically carries `Closes #<n>`,
so merging it closes the issue. `null` for prompt-dispatched runs and all plan runs.

### Event

```jsonc
{
  "id": 42,
  "run_id": "run_...",
  "seq": 7,
  "type": "run.created|run.status|phase.started|phase.finished|log|interrupt.created|interrupt.answered|artifact.updated|run.pr|run.issues|issue.created|error",
  "level": "info|warn|error",
  "message": "string|null",
  "data": { },
  "created_at": "ISO-8601"
}
```

### Interrupt

```jsonc
{
  "id": "int_...",
  "run_id": "run_...",
  "kind": "agent_question|clarify|escalation|plan_confirm|pr_review",
  "title": "string",
  "body": "string|null",
  "payload": { },
  "status": "pending|answered|cancelled",
  "response": "string|null",
  "created_at": "ISO-8601",
  "answered_at": "ISO-8601|null"
}
```

## Endpoints

### `GET /api/health`
```json
{
  "status": "ok",
  "version": "v1.2.3",
  "agent": "opencode",
  "agent_runtime": "opencode",
  "model": "claude-opus-5",
  "model_connector": "opencode-zen"
}
```

`version` is the unified release version, baked into the backend image as
`OPENFACTORY_VERSION` at build time.

`GET /health` is an alias that answers the same payload, for pollers that
probe the conventional health path instead of the API prefix.

### `GET /api/config`
Non-secret runtime info for the cockpit: active agent runtime, model connector, sandbox/repo
status, the agent roster's names, legacy/global static-check settings, and derived factory
readiness.
```json
{
  "agent": "opencode",
  "agent_runtime": "opencode",
  "version": "v1.2.3",
  "model": "claude-opus-5",
  "sandbox_enabled": true,
  "model_connector": "opencode-zen",
  "model_requires_key": true,
  "repo_connector": "github",
  "repo_default": "acme/widgets",
  "github_configured": true,
  "pr_review": true,
  "virtual_keys": true,
  "agents": ["implementer", "orchestrator", "tester", "reviewer", "planner"],
  "attempts": 3,
  "ready": true,
  "missing": [],
  "runtime_connected": true,
  "repo_connected": true,
  "runtimes": [],
  "model_connectors": []
}
```

`agents` is the roster's names only — the skills and per-agent models live on
`/api/agents`. `model` is the implementer's effective model (the database choice if the
operator switched one, else the connector default). Agent model selection is per-agent via
`/api/agents`.
`attempts` is the `OPENFACTORY_ATTEMPTS` bound: every automatic loop-back (failed checks,
failed tests, reviewer rejection, stopped rebase) spends one attempt and the `escalation`
interrupt asks the human once it is reached; a clarifying question never counts.
Static checks are configured per repository via `/api/repo-checks` (discover/edit/save); with
no saved config, the manifest's `checks:` entries are the whole gate.
`ready` is true only when a repository and an agent runtime are both connected; `missing` names the
requirement ids (`agent_runtime`, `repository`).

### `PUT /api/setup/runtime`
Connect or replace the agent runtime. The credential is validated live against the provider,
written to `.openfactory/.env`, and never returned. Request: `{"provider": "opencode", "api_key":
"..."}`. Returns the updated readiness. A failed validation returns `409` with the provider's
message and writes nothing.

### `DELETE /api/setup/runtime`
Disconnect the agent runtime and clear its credential. Returns the updated readiness.

### `PUT /api/setup/repository`
Connect or switch the default repository. Request:
`{"connector": "github", "repo": "acme/widgets", "branch": "main", "token": "..."}`. The token
is validated for read and push access, written to `.openfactory/.env`, and never returned.
`branch` and `token` are optional; omitting `token` keeps the saved one when a repository is
already connected. Returns the updated readiness; failures return `409`.

### `DELETE /api/setup/repository`
Disconnect the repository and clear its token and default. Returns the updated readiness.

### `GET /api/agents`
Every agent the factory runs: its built-in skill (shown read-only in the cockpit —
there is no operator-editable skill file) and its model choice. `available` is every id
the picker can offer — the connector's catalog (its live `/models` listing merged best-effort
with OpenCode's published catalog, `https://models.opencode.ai`) plus the bindings in force, so
a listing that lags or hides ids never narrows the choice. `current` is the effective model —
the database choice if the operator switched one, else the connector default.
```json
[
  {
    "name": "implementer",
    "skill": "# OpenFactory implementer contract\n\nYou are the implementer inside OpenFactory…",
    "model": {
      "current": "kimi-k3",
      "default": "claude-opus-5",
      "available": ["claude-opus-5", "glm-5.3", "kimi-k3"]
    }
  },
  {
    "name": "orchestrator",
    "skill": "# OpenFactory orchestrator contract\n\nYou are the orchestrator inside OpenFactory…",
    "model": { "current": "claude-haiku-5-5", "default": "claude-haiku-5-5", "available": ["…"] }
  },
  {
    "name": "tester",
    "skill": "# OpenFactory tester contract\n\nYou are the tester inside OpenFactory…",
    "model": { "current": "claude-opus-5", "default": "claude-opus-5", "available": ["…"] }
  },
  {
    "name": "reviewer",
    "skill": "# OpenFactory reviewer contract\n\nYou are the reviewer inside OpenFactory…",
    "model": { "current": "claude-opus-5", "default": "claude-opus-5", "available": ["…"] }
  },
  {
    "name": "planner",
    "skill": "# OpenFactory planner contract\n\nYou are the planner inside OpenFactory…",
    "model": {
      "current": "claude-haiku-5-5",
      "default": "claude-haiku-5-5",
      "available": ["claude-opus-5", "glm-5.3", "kimi-k3"]
    }
  }
]
```
The orchestrator, tester, implementer, and reviewer run the `implement` workflow as a
relay; the planner runs the `plan` workflow's interview. Each rides its own gateway alias
(`factory/orchestrator`, `factory/tester`, `factory/implementer` for the implementer,
`factory/reviewer`, `factory/planner`) behind its own default model, switchable per agent.

### `PUT /api/agents/{name}/model`
Switch one agent's model. The choice is persisted in the database and used from the next run
on — no restart, no gateway re-render. Any id may be tried, including ones the catalog listings
omit: the model is proven with a one-token completion against the connector's upstream before it
is saved, and a rejected or unreachable model is not saved — the provider's message is returned
instead. Request: `{"model": "kimi-k3"}`. Returns the updated agent entry.

`GET /api/health` reports the implementer's *effective* model (the database choice if any).

### `GET /api/issues`
The connected repository's open issues, for the dispatch picker — the third way an
implement run begins. Response:

```json
[
  { "number": 12, "title": "Stream the report API", "url": "https://github.com/acme/widgets/issues/12", "labels": ["feature"] }
]
```

The listing is **title-grade by design**: the issue's content is not part of it. When a
selected issue's run starts, the workflow pulls the content with the backend-owned token
and hands only text to the sandboxed agent — the agent has no GitHub access — so the
picker never carries what the prompt will.

Defaults to the connected default repository; `?repo=owner/name` overrides. `400` when no
repository is connected, `409` when the repository provider has no issues to list (the
directory provider, the test fixture), `502` when GitHub rejects the call.

### `POST /api/runs`
Create and enqueue a run.

Request:
```jsonc
{
  "task": "Add a health check endpoint",
  "repo": "acme/widgets",
  "issue": null,
  "workflow": "implement"
}
```
`workflow` is optional and defaults to `implement`. With `"workflow": "plan"`, the task is a
feature idea, not a coding assignment: the planner agent interviews the human (one question
per round, through `agent_question` interrupts), proposes a plan — a titled goal, a brief
numbered outline, one item per step — and, after the human confirms through the
`plan_confirm` interrupt (`File the issues` / `Keep refining`), files one issue per item on
the configured issue tracker (`OPENFACTORY_ISSUE_TRACKER`, GitHub today): a GitHub-safe
label derived from the goal title as each issue's label, the outline as its
introduction, the item's contribution as its in-scope section, and every other
step fenced out. The finished run carries them in
`issue_links`. Refusing to file asks for revision feedback (free text) and re-enters the
interview, so the loop closes only when the agent is satisfied *and* the human confirms.

With `issue` set, the run is **issue-driven** — the dispatch the cockpit's issue picker
sends: a short label `task` (`Issue #12: Stream the report API`) plus the issue it stands
for. The workflow — never the agent — pulls the issue's content in `prepare` and sends it as
the agent prompt, so the issue, not the label, is what the run implements; the sandboxed
agent receives text only. The published PR body statically carries `Closes #<n>`, so
merging it is what closes the issue — workflow behavior, not an agent decision. `issue`
must reference a number (`#123`, `123`, or an issue URL) and belongs to the implement
workflow only: a `plan` dispatch with `issue` returns `400`, because the plan workflow's
input is the idea itself.

`repo` may be omitted when a default repository is configured. Production runs require an
activated factory: if no repository or agent runtime is connected, the API returns `409` with
guidance back to cockpit setup. A missing `repo` with a connected default returns `400` instead
of inventing one. Test-mode processes (`OPENFACTORY_TESTING=1`) may omit it when using the
fixture provider.
Response: `201` + `Run`.

### `GET /api/runs`
List runs, newest first. Optional `?status=` filter.
Response: `Run[]`.

### `GET /api/runs/{run_id}`
Response: `Run`.

### `GET /api/runs/{run_id}/events` (SSE)
`Content-Type: text/event-stream`. Emits each `Event` as:

```
id: <event.id>
event: <event.type>
data: <json>

```

- Replays stored events first (respecting `Last-Event-ID`), then streams live events.
- Sends a comment heartbeat periodically.
- Client reconnects automatically and resends `Last-Event-ID`.

### `GET /api/runs/{run_id}/events.json`
Same events as a JSON array (useful for tests/debugging).

### `GET /api/runs/{run_id}/interrupts`
All interrupts for a run. Pending ones first.

### `POST /api/runs/{run_id}/interrupts/{interrupt_id}/respond`
Answer a pending interrupt. Re-queues the run for resume.

Request:
```jsonc
{ "response": "Yes — add tests too." }
```
Response: `200` + updated `Interrupt`. `409` if not pending.

The question kinds — `clarify` (implement runs: role-tagged, the payload's `agent`
names who asked and `return_to` where the answer goes) and `agent_question` (plan
interviews) — take any free-text answer; it is consumed by the asking agent.
Decision interrupts (`pr_review`, `escalation`, `plan_confirm`) take **only one of their listed
`choices`** (exactly, e.g. `"Reject and close"`, the escalation's `"Continue"` /
`"Cancel"`, or the plan confirm's `"File the issues"` /
`"Keep refining"`); anything else is refused with `409` and the interrupt stays pending.
Free text is never parsed into a merge, close, fail, or file action.

### `GET /api/runs/{run_id}/diff`
Unified diff + changed file list for the run's workspace, computed from `base_sha` to the run's
commit.

```jsonc
{ "diff": "diff --git …", "files": ["src/…"] }
```

## Repository static checks

Static checks are defined per repository. The gate runs a repo's configured checks after rebase and only when the repo is touched (static diff against the recorded base / uncommitted changes is non-empty).

All three endpoints read/write `{ "checks": [...], "setup_command": "..." }` (defaults to the configured default repo when `repo` is omitted). `setup_command` is an optional idempotent shell command run in a subshell in the gate container before each check (a `cd` in setup does not move the check's working directory) — use it to install dependencies (e.g. `uv sync --all-extras && cd src/frontend && pnpm install --frozen-lockfile`). Installed files must be git-ignored, since the commit stages untracked files.

### `GET /api/repo-checks?repo=owner/name`
Returns the saved configuration for the repository.
```json
{
  "checks": [
    { "name": "npm-test", "command": "npm run test", "stage": "precommit", "source": "discovered" }
  ],
  "setup_command": ""
}
```

### `PUT /api/repo-checks?repo=owner/name`
Replaces the saved checks and setup command for the repository.
```json
{
  "checks": [ { "name": "pytest", "command": "python3 -m pytest -q", "stage": "prepush", "source": "manual" } ],
  "setup_command": "uv sync --all-extras"
}
```

### `POST /api/repo-checks/discover?repo=owner/name`
Discovers common static check commands from project markers (npm scripts, pytest, ruff/pyproject, Makefile targets), merges them with existing manual checks, persists, and returns the result. The saved `setup_command` is preserved.

### `POST /api/runs/{run_id}/pull-request/sync`
Refresh `pr_state`/`merged_sha` from the repository provider (GitHub). Response: `200` + `Run`.
`409` if the run has no PR or the provider has no pull requests; `502` if GitHub rejects the call.

### `POST /api/runs/{run_id}/pull-request/close`
Reject the run's pull request: close it without merging. While a `pr_review` interrupt is
pending, rejection is the review decision — the interrupt is answered with
`Reject and close` and the graph closes the PR when the run resumes. Otherwise the PR is
closed directly (e.g. a run that ended with the PR left open). Response: `200` + `Run`.
`404` unknown run; `409` no PR, already merged, or no pull-request support; `502` if GitHub
rejects the call.

### `POST /api/runs/{run_id}/cancel`
Stop a run. `202` + `Run`.

- A `queued` or `needs_input` run is cancelled immediately (pending interrupts are
  cancelled too), and the response already shows `status: "cancelled"`.
- A `running` run is *interrupted where it stands*: the worker's cancellation watcher
  stops the graph — even in the middle of a long phase, e.g. an agent stuck in a loop —
  stops the run's sandbox containers, closes the agent session, and marks the run
  `cancelled` within a few seconds. Until then the response reports
  `"status": "running", "cancel_requested": true`.
- A run that already finished is returned unchanged.

`404` unknown run.

### `GET /api/runs/{run_id}/resume-verification`
Whether the run can be resumed for verification: a `cancelled` implement run whose
escalation decision was answered **Cancel**. Response: `{"eligible": true|false}`.
`404` unknown run.

### `POST /api/runs/{run_id}/resume-verification`
Resume a run cancelled at escalation by re-running its gates and its agent review — a
manual action for the
case where the checks or their infrastructure, not the change, were broken. The run
rebases onto the latest base (picking up any fix) and runs checks, tests, and the
agent review again,
*without* returning to any agent and *without* resetting the attempt count: a failing
gate or a rejection escalates again immediately; a passing one publishes as usual.
`202` + `Run`
(requeued, status `queued`).

`404` unknown run; `409` the run is not eligible (not cancelled, not an implement run,
or not cancelled at the escalation decision). The cockpit shows the
**Resume checks** button for exactly the eligible runs — where the Cancel button
appears while a run is active. `409` also covers an activated-factory prerequisite
failure, like other run-creating actions.

## Interrupts

### `GET /api/interrupts?status=pending`
Global interrupt inbox (across runs), for the cockpit inbox.

## System

Release version reporting and cockpit-driven stack upgrades. The cockpit's Settings > System
card uses these to show the running version and roll the stack to the latest release.

### `GET /api/system/version`
```json
{
  "current": "v1.2.3",
  "latest": "v1.3.0",
  "update_available": true,
  "release_url": "https://github.com/marianditt/openfactory/releases/tag/v1.3.0"
}
```
`latest` is checked against GitHub releases (cached briefly); `null` and
`update_available: false` when the check fails (offline, rate limited).

### `POST /api/system/upgrade`
Pull the latest release and recreate the running stack. Request: `{"force": false}` —
`force` re-applies the latest release even when it is not newer (the repair path when a
previous swap was interrupted). The backend downloads that release's rendered Compose file
into the state directory and starts a detached helper container that pulls the images and
recreates the stack. The response is sent **before** the swap:

```json
{ "status": "upgrading", "target": "v1.3.0" }
```

The cockpit then polls `GET /api/health` until the new version answers. `409` when no newer
release exists, the release assets are incomplete, or the install is a source checkout
(stack upgrades need an installed release; use `openfactory up` there).

## Error format
```jsonc
{ "detail": "human readable message" }
```
Standard FastAPI status codes (400/404/409/503).

## Notes
- All timestamps are UTC ISO-8601.
- `repo` accepts `owner/name`, a GitHub HTTPS URL, or `git@github.com:owner/name`. If `repo`
  is omitted, the backend uses `OPENFACTORY_REPO_DEFAULT`. `issue` accepts `#123`, `123`, or
  an issue URL — and makes the run issue-driven (see `POST /api/runs`): the workflow pulls
  the content and the merged PR closes the issue.
- `pr_review` interrupts carry `pr_url`, `pr_number`, `branch`, `commit_sha`, `summary`,
  `choices` (`Approve and merge`, `Reject and close`, `Leave open`), and `destructive`
  (`Reject and close` — the choices the cockpit renders as danger buttons). The answer
  must be exactly one of the listed choices; the graph compares by equality, so prose
  can never merge or close a PR. Decision interrupts render as buttons only in the
  cockpit — free text is reserved for the question kinds, `clarify` and
  `agent_question`, where the answer goes to the asking agent's own session.
- Implement runs pause on three shapes: a role-tagged `clarify` (payload `agent` +
  `return_to`; the answer returns to the asking relay agent's session), the
  `escalation` decision (payload `origin` — `checks`, `tests`, `reviewer`, or
  `conflicts` —
  with `choices` `Continue` / `Cancel`, `Cancel` the destructive one), and `pr_review`.
- Plan runs pause on the same two shapes: `agent_question` for interview questions and
  revision feedback, and a `plan_confirm` whose `choices` are `File the issues` /
  `Keep refining` (nothing destructive). The `file` phase emits one `issue.created` per
  issue and the success path emits a final `run.issues` summary — the plan workflow's
  counterpart of the implementer's `artifact.updated`.
- Issues are filed through the pluggable issue-tracker connector (`OPENFACTORY_ISSUE_TRACKER`).
  `github` is built in; plugin connectors can register more (Jira, Azure-style, …) without
  touching the graph. Partial filing failures persist the links that did land and fail the
  run with a per-issue report.
- The backend enforces one running job; extra runs stay `queued`.
