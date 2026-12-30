# API contract

Base URL: `/api`. JSON in/out unless noted. The cockpit is the only client. Requests that a browser
sends from another website get `403`.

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
  "type": "run.created|run.status|phase.started|phase.finished|log|interrupt.created|interrupt.answered|artifact.updated|run.pr|run.issues|issue.created|run.yielded|run.continued|error",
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
  "kind": "agent_question|clarify|escalation|plan_confirm|pr_review|blocked",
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
{ "status": "ok", "version": "v1.2.3" }
```

`version` is the unified release version, baked into the backend image as
`OPENFACTORY_VERSION` at build time.

`GET /health` is an alias that answers the same payload, for pollers that
probe the conventional health path instead of the API prefix.

### `GET /api/config`
Non-secret information for the cockpit.
```json
{
  "version": "v1.2.3",
  "repo_connector": "github",
  "repo_default": "acme/widgets",
  "github_configured": true,
  "pr_review": true,
  "attempts": 5,
  "ready": true,
  "missing": [],
  "account_connected": true,
  "repo_connected": true,
  "agents": ["implementer", "orchestrator", "tester", "implementation_reviewer", "planner", "plan_reviewer"],
  "quality": "balanced"
}
```

`agents` is the roster's names only; `/api/agents` has the rest. `quality` is `economical`,
`balanced`, `best`, or `null` once the user chose models of their own.
`attempts` is the `OPENFACTORY_ATTEMPTS` bound: every automatic loop-back (failed checks,
failed tests, implementation reviewer rejection, stopped rebase) spends one attempt and the `escalation`
interrupt asks the human once it is reached; the same bound also limits the relay — more
calls to either delegate than this without a commit decision escalates; a clarifying
question never counts.
Static checks are configured per repository via `/api/repo-checks` (discover/edit/save); with
no saved config, the manifest's `checks:` entries are the whole gate.
`ready` is true only when a repository and an AI account are both connected; `missing` names what
is not (`ai_account`, `repository`).

### `GET /api/accounts`
Every AI account the user can connect.
```json
[
  {
    "name": "claude-code",
    "label": "Claude",
    "description": "A Claude subscription or an Anthropic Console account.",
    "login_methods": ["Claude subscription", "Anthropic Console (pay as you go)"],
    "connected": true,
    "usage": [{ "name": "5-hour limit", "used": 0.25, "resets_at": "ISO-8601|null" }],
    "limited": [{ "model": "opus", "until": "ISO-8601" }]
  }
]
```
`usage` is what the provider last reported, from 0 to 1, and is empty when it reports nothing.

### `WS /api/accounts/{name}/login?method=<login method>`
The provider's own sign-in in a terminal. The server sends the program's output as binary messages
and its progress as JSON: `{"state": "preparing|ready|checking|connected|failed", "message": "…"}`.
The client sends `{"input": "…"}` and `{"columns": 80, "rows": 24}`. Only the cockpit's own page may
connect. Nothing is logged or stored. The sign-in ends after 15 minutes or when the socket closes.

### `DELETE /api/accounts/{name}`
Sign out and delete the stored login. `204`; `409` when a run still uses the storage.

### `GET /api/accounts/{name}/models`
The models the account offers: `[{ "id": "opus", "note": "" }]`. `note` is a warning to show.
`502` when the account cannot be asked.

### `PUT /api/setup/repository`
Connect or switch the default repository. Request:
`{"connector": "github", "repo": "acme/widgets", "branch": "main", "token": "..."}`. The token
is validated for read and push access, written to `.openfactory/.env`, and never returned.
`branch` and `token` are optional; omitting `token` keeps the saved one when a repository is
already connected. Returns the updated readiness; failures return `409`.

### `DELETE /api/setup/repository`
Disconnect the repository and clear its token and default. Returns the updated readiness.

### `GET /api/agents`
Every agent: what it does, its built-in skill (read-only), and its models in the order they are
tried.
```json
[
  {
    "name": "implementer",
    "description": "Writes the code. It never sees the tests.",
    "skill": "# OpenFactory implementer contract\n\n…",
    "models": [
      { "account": "claude-code", "model": "sonnet" },
      { "account": "opencode", "model": "opencode/big-pickle" }
    ]
  }
]
```

### `PUT /api/agents/{name}/models`
Replace one agent's list: `{"models": [{"account": "claude-code", "model": "opus"}]}`. Each new model
has to answer a short test first. Returns the agent; `409` with the reason when a model does not
answer, `422` for an empty list or a duplicate. Applies from the next round on.

### `PUT /api/quality`
Set the models of every agent by level: `{"quality": "economical|balanced|best"}`. Returns the
agents; `409` when none of the level's models answers.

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
activated factory: if no repository or AI account is connected, the API returns `409` with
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
// An escalation may also carry the human's optional note:
{ "response": "Continue", "prompt": "Delegate the fix to the tester." }
```
Response: `200` + updated `Interrupt`. `409` if not pending.

The question kinds — `clarify` (implement runs: role-tagged, the payload's `agent`
names who asked and `return_to` where the answer goes) and `agent_question` (plan
interviews) — take any free-text answer; it is consumed by the asking agent.
Decision interrupts (`pr_review`, `escalation`, `plan_confirm`, `blocked`) take **only one of their listed
`choices`** (exactly, e.g. `"Reject and close"`, the escalation's `"Continue"` /
`"Cancel"` (`"Try again"` / `"Cancel"` when its `origin` is `unavailable`), or the plan confirm's `"File the issues"` /
`"Keep refining"`); anything else is refused with `409` and the interrupt stays pending.
Free text is never parsed into a merge, close, fail, or file action. The one
optional companion is `prompt` — the note an `escalation` may carry beside its
choice (other kinds refuse it with `409`): recorded on the interrupt and
delivered to the orchestrator's next round when the choice is `Continue`, as the
human's guidance for how the relay should proceed.

### `GET /api/runs/{run_id}/diff`
Unified diff + changed file list for the run's workspace, computed from `base_sha` to the run's
commit.

```jsonc
{ "diff": "diff --git …", "files": ["src/…"] }
```

## Repository static checks

Static checks are defined per repository. The gate runs a repo's configured checks after rebase and only when the repo is touched (static diff against the recorded base / uncommitted changes is non-empty).

All three endpoints read/write `{ "checks": [...], "setup_command": "..." }` (defaults to the configured default repo when `repo` is omitted). `setup_command` is an optional shell command that runs once per round, in its own container, before the checks (a `cd` in it does not move their working directory) — use it to install dependencies (e.g. `make install`); the project declares its tools itself ([agents.md](agents.md#the-projects-tools)). It works on the round's throwaway copy, so nothing it installs reaches the commit.

### `GET /api/repo-checks?repo=owner/name`
Returns the saved configuration for the repository.
```json
{
  "checks": [
    { "name": "make-test", "command": "make test", "stage": "prepush", "source": "discovered" }
  ],
  "setup_command": ""
}
```

### `PUT /api/repo-checks?repo=owner/name`
Replaces the saved checks and setup command for the repository.
```json
{
  "checks": [ { "name": "tests", "command": "make test", "stage": "prepush", "source": "manual" } ],
  "setup_command": "make install"
}
```

### `POST /api/repo-checks/discover?repo=owner/name`
Finds the `lint`, `typecheck`, and `test` commands that the repository's base branch defines itself (Makefile targets, npm scripts, mise tasks), merges them with existing manual checks, persists, and returns the result. The saved `setup_command` is preserved. `409` if the repository cannot be read.

### Quality exceptions
Findings a human excepts from the quality gate, stored per repository in the factory database.
`Run.excepted_findings` counts those excepted in the run's latest quality round.

- `GET /api/quality-exceptions?repo=owner/name`: the repository's exceptions.
- `POST /api/quality-exceptions?repo=owner/name`: add one. `reason` is required; `expires_on`
  (`YYYY-MM-DD`, inclusive) is optional. The target depends on `scope`: `finding` takes `rule`,
  `file`, `fingerprint`; `rule` takes `rule`, `path` (glob); `path` takes `path`.
- `DELETE /api/quality-exceptions/{id}?repo=owner/name`: revoke one.

At a quality escalation, whose payload lists `findings`, the respond endpoint also accepts
`{"response": "Continue", "exceptions": {"findings": [{"rule", "file", "fingerprint"}], "reason": "…", "expires_on": null}}`.
It excepts those findings and runs the gates again without an agent round or a counted attempt.

### `POST /api/runs/{run_id}/pull-request/sync`
Refresh `pr_state`/`merged_sha` from the repository provider (GitHub). Response: `200` + `Run`.
`409` if the run has no PR or the provider has no pull requests; `502` if GitHub rejects the call.

### `GET /api/runs/{run_id}/reports`
Every finished round of the checks, quality, and tests gates, oldest first. `404` unknown run.

```json
[
  {
    "id": "0003-tests",
    "gate": "tests",
    "passed": false,
    "unavailable": false,
    "finished_at": "2026-12-30T10:37:00Z",
    "steps": [
      {
        "name": "unit",
        "command": "npm test",
        "passed": false,
        "exit_code": 1,
        "seconds": 308.8,
        "findings": 0,
        "output": "01-unit.log",
        "lines": 8431
      }
    ]
  }
]
```

`exit_code` is `null` for a step that was stopped or never started. `findings` counts what the
quality gate found.

### `GET /api/runs/{run_id}/reports/{round_id}/{output}`
The complete output of one step, as a plain text download. `404` when the run, the round, or the
file does not exist.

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
- Interrupt kinds, payloads, `destructive` choices, and cockpit affordances:
  [`architecture.md#6-human-in-the-loop-protocol`](architecture.md#6-human-in-the-loop-protocol).
- The `file` phase emits one `issue.created` per issue and the success path emits a final
  `run.issues` summary — the plan workflow's counterpart of the implementer's
  `artifact.updated`.
- Issues are filed through the pluggable issue-tracker connector (`OPENFACTORY_ISSUE_TRACKER`).
  `github` is built in; plugin connectors can register more (Jira, Azure-style, …) without
  touching the graph. Partial filing failures persist the links that did land and fail the
  run with a per-issue report.
- The backend enforces one running job; extra runs stay `queued`. Runs take turns between graph
  steps (ADR 0042), so a run can return to `queued` and later continue (`run.yielded`,
  `run.continued`).
