# OpenFactory

**An operating system for agentic software development.**

OpenFactory turns a task or issue into reviewed code. You submit work in a **cockpit**; a
**LangGraph** pipeline plans and codes using **headless OpenCode**; the result comes back as a
diff/branch and a GitHub PR that you review and merge — with every agent interaction routed back
through the cockpit.

> **Status: Milestone 1 — GitHub PRs, review/merge, and guided setup.**
> The local loop runs against a fixture repo in deterministic *fake-agent* mode, and against a
> real GitHub repo with a PAT: the backend clones from a token-free local mirror, pushes the
> branch, opens a PR, and pauses in the cockpit for approval before merging. The OpenFactory CLI
> (`openfactory init/up`) and connector scaffolds are in place. See
> [`docs/roadmap.md`](docs/roadmap.md).

## Why "operating system"?

The project borrows its shape from ROS: a runtime, a package/extension model, declarative
manifests, and a CLI that operates the whole system.

| ROS | OpenFactory |
| --- | --- |
| runtime / master | control plane (backend + event bus + state) |
| nodes / topics | LangGraph runs / events |
| packages | connectors, agent/skill/tool bundles |
| launch + params | `openfactory.yaml` manifests |
| `ros2` CLI | `openfactory` CLI |
| package registry | local connector plugins (`openfactory add connector`) |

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
        │ commit in workspace
        ▼
   backend pushes branch + opens PR (PAT stays here)
        │
        ▼
   GitHub → PR → review/merge
```

Read the full design in [`docs/architecture.md`](docs/architecture.md).

## Cockpit

A dark control room: near-black canvas, midnight-blue controls, and a light blue glow that
marks what is live. It is mobile-first and multi-page: **Runs** (dispatch and browse),
**Run detail** (phases, live stream, diff), **Inbox** (every pending decision), and
**Settings** (runtime and connectors). On phones it uses a bottom tab bar; on desktop a left
rail.

The cockpit is the **only** user entry point — agent questions, graph decisions, and PR review
all surface there as interrupts. A persistent amber badge on every
page means you can always tell when the factory is waiting on you. See
[`docs/cockpit.md`](docs/cockpit.md) for the layout and design tokens.

## Quickstart

**Prerequisites:** [`uv`](https://docs.astral.sh/uv/) and Docker with Compose v2. The CLI
currently builds images from a checkout (see the distribution note below). To work on the code
rather than run it, see [CONTRIBUTING.md](CONTRIBUTING.md).

### Option A — one-command local stack (OpenFactory CLI)

Run from an OpenFactory checkout so the CLI can find the Compose stack and build contexts:

```bash
uv sync
uv run openfactory init      # guided: agent mode, model connector, repo connector, ports, keys
uv run openfactory up        # render gateway → build if needed → compose up
uv run openfactory status    # services, health, pending decisions
```

`init` writes `openfactory.yaml` (non-secret project config), `.env` (secrets, mode `0600`),
`docker/litellm/config.yaml` (rendered from the model connector), the plugin directory, and a
Compose stack for the project. `up` derives a Compose project name from the manifest.

By default `init` selects the deterministic **fake agent**, so you can exercise the full
cockpit ↔ backend ↔ LangGraph loop with no model key and no sandbox. Choose the real agent in
the prompts (or pass `--real`) to run headless OpenCode in a hardened sandbox and open real pull
requests.

Open the cockpit at **http://localhost:5173** (backend: http://localhost:8000).

> **Distribution note:** `up` builds images from the checkout's `backend/` and `cockpit/`
> contexts. Publishing versioned images (and replacing the build contexts) is the remaining step
> for a machine with no checkout.

### Option B — manual Docker Compose (advanced)

```bash
cp .env.example .env
# set OPENFACTORY_FAKE_AGENT=0, a model key, and OPENFACTORY_GITHUB_TOKEN for real PRs
make sandbox-image
make models                  # render LiteLLM config from the model connector
docker compose up --build
```

Cockpit: http://localhost:5173 · Backend: http://localhost:8000 · LiteLLM: http://localhost:4000

> The sandbox image is built separately because job containers are launched on demand by the
> backend, not as a long-running compose service. `openfactory up` builds it automatically when
> the real agent is enabled.

### Real GitHub flow

1. Set `OPENFACTORY_REPO_CONNECTOR=github`, `OPENFACTORY_REPO_DEFAULT=owner/name`, and a PAT in
   `OPENFACTORY_GITHUB_TOKEN` (repo + pull-request scope). The token stays in the backend.
2. Submit a task with an optional issue reference (`#123` or an issue URL).
3. The backend clones from its local mirror, the agent works in a credential-free sandbox, and
   the backend pushes `openfactory/<run>` and opens a PR.
4. When `OPENFACTORY_PR_REVIEW=1`, the run pauses on a `pr_review` interrupt. Open the PR from
   the cockpit, approve to merge, or leave it open. Use **Sync** to refresh PR state.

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
- gets a **short-lived, scoped LiteLLM key** per invocation, never the master key;
- has egress restricted to the LiteLLM proxy;
- never receives GitHub credentials — the backend owns the token, clones from a local mirror, and
  pushes/merges for it;
- OpenCode permissions explicitly deny `external_directory`, `.git`, and factory-managed config.

See [`docs/architecture.md#7-security-model`](docs/architecture.md#7-security-model).

## Contributing

OpenFactory is built in the open. For the development environment, repository layout, tests, and
how to add connectors, agents, and skills, see **[CONTRIBUTING.md](CONTRIBUTING.md)**.

## License

MIT — see [`LICENSE`](LICENSE).
