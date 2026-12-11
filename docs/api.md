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
  "type": "run.created|run.status|phase.started|phase.finished|log|interrupt.created|interrupt.answered|artifact.updated|error",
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
{ "status": "ok", "fake_agent": true, "version": "0.1.0" }
```

### `GET /api/config`
Non-secret runtime info for the cockpit: fake agent flag, model aliases, active model connector,
sandbox enabled, repo connector/default, PR review, and virtual-key mode.
```json
{
  "fake_agent": true,
  "coder_model": "factory/coder",
  "planner_model": "factory/planner",
  "sandbox_enabled": false,
  "model_connector": "opencode-zen",
  "repo_connector": "fixture",
  "repo_default": null,
  "github_configured": false,
  "pr_review": true,
  "virtual_keys": true
}
```

When `OPENFACTORY_REPO_CONNECTOR=auto`, `repo_connector` reports the effective choice (`github` if
a token or default repo is configured, otherwise `fixture`).

### `POST /api/runs`
Create and enqueue a run.

Request:
```jsonc
{ "task": "Add a health check endpoint", "repo": null, "issue": null }
```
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

### `GET /api/runs/{run_id}/diff`
Unified diff + changed file list for the run's workspace, computed from `base_sha` to the run's
commit.

```jsonc
{ "diff": "diff --git …", "files": ["src/…"] }
```

### `POST /api/runs/{run_id}/pull-request/sync`
Refresh `pr_state`/`merged_sha` from the repository provider (GitHub). Response: `200` + `Run`.
`409` if the run has no PR or the provider has no pull requests; `502` if GitHub rejects the call.

### `POST /api/runs/{run_id}/cancel`
Request cancellation. `202` + `Run`.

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
- `pr_review` interrupts carry `pr_url`, `pr_number`, `branch`, `commit_sha`, `summary`, `plan`, and
  `choices` (`Approve and merge`, `Leave open`).
- The backend enforces one running job; extra runs stay `queued`.
