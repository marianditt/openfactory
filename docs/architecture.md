# Architecture

This document describes OpenFactory's intended architecture and the subset implemented in
Milestone 0. It is the source of truth for how the pieces fit together.

## 1. Vocabulary

- **Cockpit** — the single user entry point. A React/TypeScript app for submitting work, watching
  progress, answering interrupts, and reviewing diffs/PRs. Agents never talk to the user directly.
- **Control plane / backend** — Python FastAPI service. Owns state, the job queue, the LangGraph
  worker, connectors, and the sandbox driver.
- **Run** — one unit of work: a task/issue against one repo. A run moves through a state machine
  and may pause on an **interrupt**.
- **Interrupt** — a typed request for human input (`agent_question`, `graph_decision`,
  `pr_review`). Answering it resumes the run. All interrupts surface in the cockpit.
- **Connector** — an adapter to an external system (GitHub, Jira, AWS, Grafana…). Milestone 0 ships
  a local fixture connector; Milestone 1 adds GitHub. Connectors are selected by configuration, not
  hardcoded, and the repo under work is a per-run parameter.
- **Model connector** — the source of models behind the stable aliases (`factory/coder`,
  `factory/planner`). Exactly like a repo connector is the source of code, a model connector decides
  what the aliases resolve to (OpenCode Zen, an OpenAI-compatible gateway, later Anthropic/AWS…).
  See [`models.md`](models.md).
- **Sandbox** — an ephemeral container that runs headless OpenCode against a credential-free clone.
- **Gateway** — the LiteLLM proxy. All model traffic flows through it; it owns retries, fallbacks,
  virtual keys, and error signals.

## 2. Components

```
Cockpit ──REST + SSE──▶ Backend ──SQLite──▶ runs / events / interrupts / LangGraph checkpoints
                          │
                          ├─ Worker (1 job at a time) ──▶ LangGraph graph
                          │                                  │
                          │                                  ├─ AgentRunner (fake | OpenCode)
                          │                                  └─ RepoProvider (fixture | GitHub)
                          │
                          ├─ SandboxDriver ──docker run──▶ sandbox container (OpenCode)
                          │
                          └─ LiteLLM client ──▶ LiteLLM proxy ──▶ upstream provider(s)
```

### Backend (modular monolith)

One Python process hosts the API and a background worker. State and the queue are behind
interfaces so we can split the worker or swap SQLite for Postgres/Redis later. With one job at a
time, this is simple and adequate.

- `config` — environment-driven settings.
- `db` / `store` — SQLite schema and repositories (runs, events, interrupts).
- `events` — append-only event log + in-process pub/sub for SSE.
- `worker` — claims queued runs, executes/resumes the graph, marks results.
- `automation` — LangGraph state, graph, nodes, runner.
- `agents` — AgentRunner implementations: deterministic fake + OpenCode.
- `sandbox` — Docker invocation with security flags.
- `opencode` — config injection, command building, result-protocol parsing.
- `connectors` — repo providers (fixture now; GitHub later) and model connectors (LiteLLM config).
- `api` — FastAPI routes + SSE.

### Packaging

The repo is a single **uv workspace** rooted at `pyproject.toml`; `backend/` is the first member.
This keeps one lockfile and one virtualenv for local development while leaving room to extract
shared packages (protocol, connector SDK) without moving the world. The cockpit is a separate pnpm
project under `cockpit/`. Runtime is packaged with Docker images built from each directory.

### Cockpit

Single-page app. TanStack Query owns server state; SSE pushes live events. React Flow renders the
LangGraph phases. Interrupts render as typed cards. A small unified-diff viewer shows changes.

The visual language is a dark control room: a near-black canvas, midnight-blue control surfaces, and
a light-blue glow reserved for what is live. The cockpit is the *only* user entry point. Layout,
tokens, and component inventory: [`cockpit.md`](cockpit.md).

## 3. Request lifecycle

1. User submits `{task, repo?, issue?}` in the cockpit → `POST /api/runs`.
2. Backend inserts a `queued` run and emits `run.created`.
3. Worker claims it (atomically `queued → running`) and emits `run.status` + `phase.started`.
4. LangGraph runs `intake → plan`. The planner may return a clarifying question.
5. If a question exists, the `clarify` node calls LangGraph `interrupt()`; the run becomes
   `needs_input` and an `agent_question` interrupt is stored/emitted. The worker stops.
6. Cockpit shows the card; user answers → `POST /api/runs/{id}/interrupts/{iid}/respond`.
7. Backend marks the interrupt answered, re-queues the run for resume. The worker calls the graph
   with `Command(resume=answer)`; `clarify` returns and the graph continues.
8. `code` runs the agent (fake or OpenCode in the sandbox). `commit` records branch/sha and diff.
9. Run becomes `succeeded` (or `failed` with an error event). Cockpit shows the diff.

Milestone 1 inserts `review → push → open PR → (pr_review interrupt) → merge` between commit and
done.

## 4. State machine

```
queued ──▶ running ──▶ succeeded
   ▲          │  ▲
   │          ▼  │ resume
   │     needs_input
   │          │
   └──────────┘ (answer)
              │
              ▼
           failed / cancelled
```

- **queued** — waiting for the worker (new run or a resume).
- **running** — worker is executing the graph.
- **needs_input** — paused on an interrupt.
- **succeeded / failed / cancelled** — terminal.

Only one run may be `running` at a time in Milestone 0.

## 5. Data model (SQLite)

```
runs(id, status, task, repo, issue, branch, commit_sha, plan, summary, question,
     error, resume, awaiting_interrupt_id, created_at, updated_at, started_at, finished_at)
events(id, run_id, seq, type, level, message, data, created_at)
interrupts(id, run_id, kind, title, body, payload, status, response, created_at, answered_at)
```

- `events` is append-only and drives SSE replay (`Last-Event-ID`).
- LangGraph checkpoints live in a separate SQLite database managed by the checkpointer.
- JSON payloads are stored as TEXT and (de)serialized at the repository boundary.

## 6. Human-in-the-loop protocol

All human input is an interrupt with a `kind`:

| kind | Raised by | Payload | Cockpit affordance |
| --- | --- | --- | --- |
| `agent_question` | planner/build agent | question text, optional choices | free-text answer |
| `graph_decision` | LangGraph node | prompt + choices (e.g. retry/abort) | choice buttons |
| `pr_review` | review step (M1) | diff summary, PR link | approve / request changes |

OpenCode headless is one-shot, so agent questions are mediated by the graph: agents emit a
structured sentinel, the runner parses it, and a dedicated `clarify` node raises the interrupt
(see `docs/opencode-integration.md`). On resume, `interrupt()` returns the answer and the graph
continues without re-running side effects that happened before the pause.

## 7. Security model

The agent is untrusted. Layered controls:

1. **Container isolation** — one container per job; workspace mounted RW; no other host mounts;
   read-only root with tmpfs for `/tmp` and `$HOME`; no Docker socket.
2. **Clean environment** — launched with an explicit allowlist of variables; no user session env,
   no SSH keys, no cloud credentials.
3. **Scoped credentials** — only a per-job LiteLLM virtual key is injected. GitHub tokens never
   enter the sandbox.
4. **Network egress** — the sandbox joins an `internal` Docker network whose only other member is
   LiteLLM. It cannot reach the backend, the internet, or the host.
5. **Process hardening** — non-root user, `--cap-drop ALL`, `no-new-privileges`, pids/memory/CPU
   limits, wall-clock timeout.
6. **OpenCode permissions** — explicit deny for `external_directory`, `.git/**`, factory-managed
   config, pushes, and network tools. `--auto` resolves any remaining `ask` to allow, while
   configured `deny` rules still win. The container is the real boundary; permissions are defense
   in depth.
7. **Git credential isolation** — the backend keeps a token-bearing mirror. Jobs get a
   credential-free clone. The backend fetches the job's commit and pushes, then opens the PR.

## 8. Git isolation & credentials (design)

```
backend mirror (has PAT)
      │  clone file:///… (no credentials)
      ▼
job workspace (sandbox, no remote creds)
      │  commit
      ▼
backend  git fetch <workspace> <branch>
      │  push  (PAT lives only here)
      ▼
GitHub → PR
```

Milestone 0 uses a fixture repo and skips push/PR; the workspace/commit/diff path is real.

## 9. OpenCode integration

Per job the backend writes a factory-managed bundle into the workspace:

```
opencode.json                 providers → LiteLLM, permissions, model/agent defaults
.opencode/agents/*.md         planner + builder agent definitions
.opencode/skills/*/SKILL.md   injected skills
AGENTS.md                     repository instructions
```

Then runs:

```bash
opencode run --standalone --archived --auto --format json \
  --agent factory-builder --model factory/coder "<prompt>"
```

Details, exact config, and the result protocol: [`opencode-integration.md`](opencode-integration.md).

## 10. LiteLLM gateway

- Compose service exposing an OpenAI-compatible API.
- `model_list` maps friendly names (`coder`, `planner`) to upstream models. It is **rendered from the
  selected model connector** (`openfactory models render` / `make models`) instead of hand-edited.
- Agents and OpenCode reference stable aliases (`factory/coder`, `factory/planner`); swapping the
  connector or upstream model does not touch prompts or agent config.
- Per-job virtual keys (M1) scope spend and isolate failures. In M0 the sandbox receives the master
  key as `OPENFACTORY_LLM_KEY` — acceptable for a single local user, replaced by scoped keys in M1.
- Retries/fallbacks and error mapping live at the proxy; the backend observes failures through
  exit codes, agent output, and proxy health/logs.
- OpenCode reaches it through a custom OpenAI-compatible provider whose `baseURL` points at the
  proxy inside the sandbox network.

## 11. Extension points

- **Connectors** — implement a `RepoProvider`/integration interface; register via manifest (M2).
- **Agents** — add Markdown agent definitions under `.opencode/agents/` (bundled per run).
- **Skills** — add `SKILL.md` folders under `.opencode/skills/`.
- **Tools** — OpenCode built-ins, MCP servers, or plugins (`mcp` / `plugins` config).
- **Models** — add LiteLLM `model_list` entries; reference them as `factory/<name>`.

## 12. Explicit non-goals for Milestone 0

- GitHub, Jira, AWS, Grafana connectors (interfaces exist; GitHub lands in M1).
- Multi-repo runs, parallel jobs, multi-user/auth.
- Production hardening of the sandbox (M1 includes the hardened pass + tests).
- Native installer (the wizard wraps Compose in M1).
