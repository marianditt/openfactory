# API contract

Base URL: `/api`. JSON in/out unless noted. The cockpit is the only client.

## Models

### Run

```jsonc
{
  "id": "run_...",
  "status": "queued|running|needs_input|succeeded|failed|cancelled",
  "task": "string",
  "repo": "string|null",
  "issue": "string|null",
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

### Event

```jsonc
{
  "id": 42,
  "run_id": "run_...",
  "seq": 7,
  "type": "run.created|run.status|phase.started|phase.finished|log|interrupt.created|interrupt.answered|artifact.updated|run.pr|error",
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
  "kind": "agent_question|graph_decision|pr_review",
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
  "version": "0.1.0",
  "agent": "opencode",
  "agent_runtime": "opencode",
  "model": "claude-opus-5",
  "model_connector": "opencode-zen"
}
```

### `GET /api/config`
Non-secret runtime info for the cockpit: the concrete agent model, the active agent
runtime, active model connector, whether that connector needs a key, sandbox enabled, repo
connector/default, PR review, virtual-key mode, the static-checks configuration, and derived
factory readiness.
```json
{
  "agent": "opencode",
  "agent_runtime": "opencode",
  "model": "claude-opus-5",
  "sandbox_enabled": true,
  "model_connector": "opencode-zen",
  "model_requires_key": true,
  "repo_connector": "github",
  "repo_default": "acme/widgets",
  "github_configured": true,
  "pr_review": true,
  "virtual_keys": true,
  "static_check_command": "ruff check .",
  "checks_auto": false,
  "checks_attempts": 3,
  "ready": true,
  "missing": [],
  "runtime_connected": true,
  "repo_connected": true,
  "runtimes": [
    {
      "name": "opencode",
      "label": "OpenCode",
      "description": "Headless OpenCode driven through the sandbox.",
      "available": true,
      "connected": true
    }
  ]
}
```

`model` is the concrete upstream id the agent runs, not the stable `factory/coder` alias.
`static_check_command` is empty and `checks_auto` false when no checks are configured — the
gate is skipped entirely in that case. `ready` is true only when a repository and an agent
runtime are both connected; `missing` names the requirement ids (`agent_runtime`, `repository`)
the cockpit turns into guidance.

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
Every agent the factory runs: its resolved skill and its model choice. `available` is the
connector's live catalog (best effort, empty when the endpoint is unreachable); `current` is
the effective model — the database choice if the operator switched one, else the connector
default.
```json
[
  {
    "name": "implementer",
    "skill": "# OpenFactory conventions\n\nYou are an agent operating inside OpenFactory…",
    "model": {
      "current": "kimi-k3",
      "default": "claude-opus-5",
      "available": ["claude-opus-5", "glm-5.3", "kimi-k3"]
    }
  }
]
```

### `PUT /api/agents/{name}/model`
Switch one agent's model. The choice is persisted in the database and used from the next run
on — no restart, no gateway re-render. The model id is validated against the connector's
catalog when the catalog is reachable. Request: `{"model": "kimi-k3"}`. Returns the updated
agent entry.

`GET /api/health` reports the implementer's *effective* model (the database choice if any).

### `POST /api/runs`
Create and enqueue a run.

Request:
```jsonc
{ "task": "Add a health check endpoint", "repo": "acme/widgets", "issue": null }
```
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

`agent_question` interrupts take any free-text answer — it is consumed by the agent.
Decision interrupts (`pr_review`, `graph_decision`) take **only one of their listed
`choices`** (exactly, e.g. `"Reject and close"`); anything else is refused with `409`
and the interrupt stays pending. Free text is never parsed into a merge, close, or
fail action.

### `GET /api/runs/{run_id}/diff`
Unified diff + changed file list for the run's workspace, computed from `base_sha` to the run's
commit.

```jsonc
{ "diff": "diff --git …", "files": ["src/…"] }
```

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

### `GET /api/interrupts?status=pending`
Global interrupt inbox (across runs), for the cockpit inbox.

## Error format
```jsonc
{ "detail": "human readable message" }
```
Standard FastAPI status codes (400/404/409/503).

## Notes
- All timestamps are UTC ISO-8601.
- `repo` accepts `owner/name`, a GitHub HTTPS URL, or `git@github.com:owner/name`. `issue` accepts
  `#123` or an issue URL. If `repo` is omitted, the backend uses `OPENFACTORY_REPO_DEFAULT`.
- `pr_review` interrupts carry `pr_url`, `pr_number`, `branch`, `commit_sha`, `summary`,
  `choices` (`Approve and merge`, `Reject and close`, `Leave open`), and `destructive`
  (`Reject and close` — the choices the cockpit renders as danger buttons). The answer
  must be exactly one of the listed choices; the graph compares by equality, so prose
  can never merge or close a PR. Decision interrupts render as buttons only in the
  cockpit — free text is reserved for `agent_question`, where the answer goes to the
  agent.
- The backend enforces one running job; extra runs stay `queued`.
