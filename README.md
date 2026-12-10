# OpenFactory

**An operating system for agentic software development.**

OpenFactory turns a task or issue into reviewed code. You submit work in a **cockpit**; a
**LangGraph** pipeline plans and codes using **headless OpenCode**; the result comes back as a
diff/branch (and, from Milestone 1, a GitHub PR) that you review and merge — with every agent
interaction routed back through the cockpit.

> **Status: Milestone 0 — local walking skeleton.**
> The full loop runs locally against a fixture repo in deterministic *fake-agent* mode, and is
> wired for a real OpenCode + LiteLLM sandbox. GitHub, the setup wizard, and hardened sandboxing
> are Milestone 1. See [`docs/roadmap.md`](docs/roadmap.md).

## Why "operating system"?

The project borrows its shape from ROS: a runtime, a package/extension model, declarative
manifests, and a CLI that operates the whole system.

| ROS | OpenFactory |
| --- | --- |
| runtime / master | control plane (backend + event bus + state) |
| nodes / topics | LangGraph runs / events |
| packages | connectors, agent/skill/tool bundles |
| launch + params | `openfactory.yaml` manifests (Milestone 1) |
| `ros2` CLI | `openfactory` setup wizard (Milestone 1) |
| package registry | connector/skill catalog (later) |

## Architecture at a glance

```
┌──────────────────────── Cockpit (React/TS) ────────────────────────┐
│ prompt · run board · phase graph · live logs · interrupts · diff    │
└───────────────▲───────────────────────────────┬────────────────────┘
        SSE / REST                              │ POST actions
                │                               ▼
┌───────────────┴──────── OpenFactory Backend (FastAPI) ─────────────┐
│ API · SSE hub · SQLite(runs/events/interrupts/checkpoints)          │
│ queue (1 at a time) · LangGraph worker · RepoConnector              │
└───────┬───────────────────────────────┬────────────────────────────┘
        │ spawn per job (hardened)      │ proxy calls
        ▼                               ▼
┌──────────────────┐          ┌─────────────────────┐
│ sandbox container│  LLM →   │ LiteLLM proxy       │→ provider(s)
│ opencode run     │─────────▶│ virtual keys, retry │
│ cloned workspace │          └─────────────────────┘
└──────────────────┘
        │ commits (backend fetches, then pushes — M1)
        ▼
   GitHub (PAT) → branch → PR
```

Read the full design in [`docs/architecture.md`](docs/architecture.md).

## Cockpit

A dark control room: near-black canvas, midnight-blue controls, and a light blue glow that
marks what is live. It is mobile-first and multi-page: **Runs** (dispatch and browse),
**Run detail** (phases, live stream, diff), **Inbox** (every pending decision), and
**Settings** (runtime and connectors). On phones it uses a bottom tab bar; on desktop a left
rail.

The cockpit is the **only** user entry point — agent questions, graph decisions, and (from
Milestone 1) PR review all surface there as interrupts. A persistent amber badge on every
page means you can always tell when the factory is waiting on you. See
[`docs/cockpit.md`](docs/cockpit.md) for the layout and design tokens.

## Quickstart

### Option A — fake-agent mode (no keys, no Docker sandbox)

Deterministic agent that edits the fixture repo and asks one clarifying question, so you can
exercise the whole cockpit ↔ backend ↔ LangGraph loop.

```bash
make install                 # uv workspace + backend deps, pnpm install cockpit
make dev-backend             # terminal 1 → http://localhost:8000
make dev-cockpit             # terminal 2 → http://localhost:5173
make demo                    # optional: dispatch a run and follow it
```

`make smoke` runs an end-to-end check against a running backend (create → interrupt → answer →
diff).

### Option B — full local stack with Docker Compose

```bash
cp .env.example .env
# set OPENFACTORY_FAKE_AGENT=0 and add an upstream model key to use the real agent
make sandbox-image
make models                  # render LiteLLM config from the model connector
docker compose up --build
```

Cockpit: http://localhost:5173 · Backend: http://localhost:8000 · LiteLLM: http://localhost:4000

> The sandbox image is built separately because job containers are launched on demand by the
> backend, not as a long-running compose service.

## Repository layout

```
backend/   Python control plane: FastAPI API, SQLite state, worker, LangGraph, OpenCode driver
cockpit/   React + TypeScript cockpit (Vite, shadcn-style UI, TanStack Query, React Flow, SSE)
docker/    Compose helpers: LiteLLM config, sandbox image
fixtures/  Demo repo the walking skeleton operates on
docs/      Architecture, API contract, OpenCode integration, roadmap, ADRs
scripts/   Demo + smoke helpers
```

## Documentation

- [`docs/architecture.md`](docs/architecture.md) — components, data flow, state machine, security
- [`docs/api.md`](docs/api.md) — REST + SSE contract
- [`docs/opencode-integration.md`](docs/opencode-integration.md) — injection, permissions, sandbox
- [`docs/models.md`](docs/models.md) — upstream/downstream, model connectors, LiteLLM
- [`docs/cockpit.md`](docs/cockpit.md) — cockpit layout and the dark control-room design language
- [`docs/roadmap.md`](docs/roadmap.md) — milestones and acceptance criteria
- [`docs/adr/`](docs/adr/) — architecture decision records

## Safety

The agent is treated as untrusted:

- runs in a container with **workspace-only** mounts and a clean environment;
- gets a **scoped LiteLLM key**, never the user's session secrets;
- has egress restricted to the LiteLLM proxy;
- never receives GitHub credentials — the backend owns the token and pushes for it;
- OpenCode permissions explicitly deny `external_directory`, `.git`, and factory-managed config.

See [`docs/architecture.md#security-model`](docs/architecture.md#security-model).

## License

MIT — see [`LICENSE`](LICENSE).
