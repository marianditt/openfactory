# Contributing to OpenFactory

Thanks for helping build OpenFactory. This guide is for people working **on the repository** —
setting up a dev environment, running tests, and extending the system. If you just want to **use**
OpenFactory, start with the [README](README.md).

## Ways to contribute

- Report bugs and request features (include reproduction steps).
- Improve documentation, examples, and ADRs.
- Add connectors, agents, skills, or tools.
- Pick up items from the [roadmap](docs/roadmap.md).

## Prerequisites

| Tool | Why |
| --- | --- |
| Python 3.11+ | Backend (`requires-python = ">=3.11"`) |
| [`uv`](https://docs.astral.sh/uv/) | Python workspace + dependency management |
| Node.js 22 + [pnpm](https://pnpm.io/) | Cockpit dev server and typecheck |
| Docker Engine + Compose v2 | Sandbox jobs and the full stack |
| git | Of course |

The cockpit image pins `pnpm@12.8.2`; for local work use a recent pnpm (`npm install -g pnpm`).
The fake agent needs no model key and no Docker sandbox, so you can do most backend work with only
Python and `uv`.

## Repository layout

```
backend/            Python control plane
  src/openfactory/
    api/            FastAPI routes + SSE
    automation/     LangGraph graph, runner, state
    agents/         fake (deterministic) and OpenCode agent runners
    connectors/     repo providers, model connectors, GitHub client, plugin loader
    opencode/       bundle injection, NDJSON parsing, LiteLLM virtual keys
    sandbox/        hardened Docker invocation
    manifest.py     openfactory.yaml schema + .env rendering
    cli.py          lifecycle, guided setup, diagnostics, scaffolds
    scaffold.py     connector templates
    config.py       pydantic settings
    db.py/store.py  SQLite schema, migrations, persistence
    worker.py       in-process queue (one job at a time)
cockpit/            React + TypeScript cockpit
  src/
    pages/          Runs, Run detail, Inbox, Settings
    components/     nav, composer, phase graph, log stream, diff, interrupts, PR card
    hooks/          TanStack Query + SSE
    lib/            API client, types, formatting
docker/             LiteLLM config and the sandbox image
fixtures/           Demo repo used by the fake agent
docs/               Architecture, API, OpenCode integration, models, roadmap, ADRs
scripts/            Demo, smoke test, sandbox verification
```

## Set up a development environment

```bash
git clone https://github.com/marianditt/openfactory.git
cd openfactory
make install          # uv sync --all-packages --all-extras + pnpm install
```

`make install` installs the backend workspace and cockpit dependencies. A local `.env` is optional
for fake-agent work; copy `.env.example` to `.env` when you need overrides. The `openfactory`
console script is installed into the workspace virtualenv, so run it as `uv run openfactory …` (or
activate `.venv`). Check your setup with:

```bash
uv run openfactory doctor
```

## Run locally with hot reload

```bash
make dev-backend      # terminal 1 → http://localhost:8000 (fake agent by default)
make dev-cockpit      # terminal 2 → http://localhost:5173
```

Dispatch a run and follow it from the terminal:

```bash
make demo
OPENFACTORY_DEMO_ANSWER="Yes, add a test" make demo   # answer the clarify interrupt automatically
```

The backend runs the deterministic fake agent unless `OPENFACTORY_FAKE_AGENT=0`. For the real
OpenCode agent you also need a model key, a rendered LiteLLM config, and the sandbox image (see
below).

## Tests and checks

Run these before opening a pull request:

```bash
make test             # pytest backend/tests (async tests run in auto mode)
make lint             # ruff check backend + cockpit tsc --noEmit
cd cockpit && pnpm build   # production build
```

End-to-end and sandbox checks (need a running stack/Docker):

```bash
make smoke            # create → interrupt → answer → diff against a running backend
make sandbox-check    # verify the sandbox network blocks public egress
```

Guidelines:

- Add tests for new behavior and bug fixes. Parser, graph-routing, and connector edge cases are
  especially valuable.
- GitHub provider tests use a local bare remote plus a mocked API, so they need **no PAT** and no
  network. Follow that pattern for network-facing code.
- Keep the fake agent deterministic so tests stay stable.

## Build images

```bash
make sandbox-image                 # builds openfactory-sandbox:dev
docker compose build backend cockpit
```

`openfactory up` builds these automatically; the explicit commands are useful when iterating on the
Dockerfiles.

## Extending OpenFactory

### Add a model or repository connector

```bash
uv run openfactory add connector model my-gateway
uv run openfactory add connector repo my-forge
```

Scaffolds are written to `openfactory_plugins/` (or `plugins.path` in `openfactory.yaml`) and are
imported at backend startup. Each plugin registers itself with `register_model_connector` or
`register_repo_provider`. Inspect what is loaded with:

```bash
uv run openfactory models connectors
```

Select your connector with `OPENFACTORY_MODEL_CONNECTOR` / `OPENFACTORY_REPO_CONNECTOR`. See
[`docs/models.md`](docs/models.md) and [`docs/architecture.md`](docs/architecture.md#11-extension-points).

### Add agents, skills, or tools

Agent definitions and skills are bundled into the job workspace per run (`.opencode/agents/`,
`.opencode/skills/`); tools can be OpenCode built-ins, MCP servers, or plugins. Agents reference
the stable aliases `factory/coder` and `factory/planner`, so changing upstream models does not
require touching prompts. See [`docs/opencode-integration.md`](docs/opencode-integration.md).

### Larger changes

Write or update an ADR in [`docs/adr/`](docs/adr/) for architecture-affecting decisions, and update
the relevant docs. Keep the cockpit as the **only** user entry point: new questions, graph
decisions, and review steps must surface there as interrupts.

## Conventions

- **Python** — `ruff` (`E, F, I, UP, B`, line length 100), type hints, `async`/`await` throughout the
  backend. Run `make lint`.
- **TypeScript** — strict mode; run `pnpm typecheck` (part of `make lint`).
- **Security boundaries** — the sandbox is untrusted. Keep mounts workspace-only, pass secrets only
  through the backend, and never hand the sandbox a GitHub token or the LiteLLM master key. See
  [`docs/architecture.md#7-security-model`](docs/architecture.md#7-security-model).
- **Generated/runtime files** — do not commit `.env`, `data/`, databases, or `openfactory_plugins/`;
  they are gitignored.

## Pull request workflow

1. Branch from `main`.
2. Keep commits small and focused; write clear messages.
3. Run `make test` and `make lint` (plus `pnpm build` for cockpit changes).
4. Update docs and add an ADR when behavior or architecture changes.
5. Open a pull request describing the change and how you verified it; link related issues.

There is no CI pipeline configured yet, so local checks are the gate. Please paste the relevant
output in the PR.

## Reporting issues and security

- For bugs, include steps to reproduce, expected vs. actual behavior, and the relevant
  versions/configuration.
- For security-sensitive reports, contact the maintainers privately instead of filing a public
  issue.

## License

OpenFactory is MIT-licensed. By contributing, you agree that your contributions are provided under
the same license.
