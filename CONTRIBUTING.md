# Contributing to OpenFactory

Thanks for helping build OpenFactory. This guide is for people working **on the repository** —
setting up a dev environment, running tests, and extending the system. If you just want to **use**
OpenFactory, start with the [README](README.md).

## Ways to contribute

- Report bugs and request features (include reproduction steps).
- Improve documentation, examples, and ADRs.
- Add connectors or tools; extend the factory's agent roster (its skills are
  factory-owned contracts, so a new role is a source change, not a config drop).

## Prerequisites

| Tool | Why |
| --- | --- |
| Go 1.25+ | The `openfactory` CLI (`src/cli/`) |
| Python 3.13+ | Backend (`requires-python = ">=3.13"`) |
| [`uv`](https://docs.astral.sh/uv/) | Python workspace + dependency management |
| Node.js 22 + [pnpm](https://pnpm.io/) | Cockpit dev server and typecheck |
| Docker Engine + Compose v2 | Sandbox jobs and the full stack |
| git | Of course |

The cockpit image pins `pnpm@12.8.2`; for local work use a recent pnpm (`npm install -g pnpm`).
The root `mise.toml` declares these tools for the checks; with [mise](https://mise.jdx.dev),
`mise install` sets them up on your machine too.
The **test factory** (deterministic agent + fixture repository) needs no AI account and no Docker
sandbox, so you can do most backend work with only Python and `uv`. It is opt-in and never part of
a production configuration.

## Repository layout

```
src/backend/       Python control plane
  openfactory/
    api/            FastAPI routes + SSE
    automation/     LangGraph graphs (implement relay, plan interview), runner, state
    agents/         the agent runner, skills, run dossier, message tools, conversations
    accounts.py     connected AI accounts: sign-in, models, quality levels
    harnesses/      one adapter per AI program
    presets.py      the default models of the quality levels
    terminal.py     the sign-in window's connection
    egress.py       the agents' host filter
    views.py        role-specific workspace projections built from the manifest
    layout.py       the apps: layout contract — parsing, validation, classification
    checks.py       the static-checks gate: specs, discovery, containerized runner
    steps.py        one folder per step of a run, with everything the step left
    factory_results.py  what the factory's own steps report
    toolchain.py    the project's declared tools, installed once per list into an image
    testing/        test-only fake relay + planner agents, fixture provider, installer
    connectors/     repo providers, issue trackers, plugin loader
    sandbox/        hardened Docker invocation
    manifest.py     manifest schema
    paths.py        canonical state locations for generated files
    system.py       release version reporting + cockpit-driven stack upgrades
    config.py       pydantic settings
    db.py/store.py  SQLite schema, migrations, persistence
    worker.py       in-process queue (one job at a time)
  tests/           the backend's pytest suite
src/cli/           The openfactory CLI — one static Go binary
  cmd/openfactory/ entrypoint and command dispatch
  internal/        state resolution, bootstrap, compose/docker wrappers, upgrade
  internal/assets/ the release Compose template, completions
src/frontend/      React + TypeScript cockpit (pnpm project)
  src/
    pages/          Runs, Run detail, Inbox, Setup, and the settings pages
    components/     nav, composer, phase graph, log stream, diff, interrupts, PR card
    hooks/          TanStack Query + SSE
    lib/            API client, types, pipeline specs, formatting
src/agent-tools/      the factory tools inside the agent image (Go)
docker/agent/         the minimal agent sandbox image
docker/checks/        the checks (gate) sandbox image, without any language
fixtures/           Fixture repo used only by the test factory
docs/               Architecture, API, agents, AI accounts, cockpit, ADRs
scripts/            Installer, demo, smoke test, sandbox verification
```

The root `openfactory.yaml` is the workspace layout manifest: its `apps:` registry declares
each app's source directory and test files — the backend (`src/backend`, tests
`src/backend/tests/**`), the CLI (`src/cli`, tests `src/cli/**/*_test.go`), the
agents' tools (`src/agent-tools`, tests `src/agent-tools/**/*_test.go`), and the
cockpit (`src/frontend`, tests `src/frontend/src/**/*.test.{ts,tsx}`) — the same contract
OpenFactory enforces on the repositories it runs (see `fixtures/demo-repo/openfactory.yaml`
for the schema).

## Set up a development environment

```bash
git clone https://github.com/marianditt/openfactory.git
cd openfactory
uv sync --all-packages --all-extras                                # backend
(cd src/frontend && pnpm install)                                  # cockpit
(cd src/cli && go build -o ../../bin/openfactory ./cmd/openfactory)  # CLI
```

The cockpit's dev-only test toolchain (vitest, jsdom, Testing Library) installs with the
cockpit; the first `pnpm install` after a cockpit dependency change refreshes
`src/frontend/pnpm-lock.yaml`, so commit the refreshed lockfile alongside `package.json` to keep image
and CI installs pinned. A local env file is optional for test-factory work; copy `.env.example` to
`.openfactory/.env` (or a root `.env` for quick overrides) when you need non-default settings.
Generated project state — manifest, secrets, Compose stack, plugins, and data —
all lives under `.openfactory/` when you work in the checkout (dev mode); delete it with
`./bin/openfactory reset`. Check your setup with:

```bash
./bin/openfactory doctor
```

## Run locally with hot reload

The production path needs a real AI account and repository. For backend work without
either, run the explicit test factory:

```bash
# terminal 1: deterministic agent + fixture repository
OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture \
  uv run uvicorn openfactory.api.app:app --reload --port 8000

# terminal 2
cd src/frontend && pnpm dev      # → http://localhost:5173
```

Dispatch a run and follow it from the terminal:

```bash
./scripts/demo.sh
OPENFACTORY_DEMO_ANSWER="Yes, add a test" ./scripts/demo.sh   # answer the clarify interrupt automatically
```

Without `OPENFACTORY_TESTING=1`, the backend runs real agents. You then connect an AI account in
the cockpit and need the sandbox images. `./bin/openfactory up` builds them and starts the full
stack from the checkout.

## Tests and checks

See [`docs/testing.md`](docs/testing.md) for the production/test-factory split and the unit,
component, integration, acceptance, and end-to-end tiers.

Before opening a pull request, run the commands in
[Running the suite](docs/testing.md#running-the-suite).

End-to-end and sandbox checks (need a running stack/Docker):

```bash
uv run python scripts/smoke_backend.py   # create → interrupt → answer → diff against a running backend
./scripts/verify_sandbox.sh              # verify that agents reach their AI providers only
```

Guidelines:

- Add tests for new behavior and bug fixes. Parser, graph-routing, connector, and CLI-resolution
  edge cases are especially valuable.
- GitHub provider tests use a local bare remote plus a mocked API, so they need **no PAT** and no
  network. Follow that pattern for network-facing code.
- Keep the test agent deterministic so tests stay stable.
- Never import `openfactory.testing` from production modules. The test factory is guarded by
  `Settings(testing=True)` and production startup rejects fixture/fake defaults.

## Releases

Pushes to `main` are releases (`.github/workflows/release.yml`): tests run, the next semver is
derived from Conventional Commits (`feat` → minor, `fix` → patch, breaking → major, default
patch), and one version tags the CLI binaries (linux amd64, with checksums), the
backend/cockpit/agent/gate images on ghcr.io, and the rendered Compose stack — all attached to a
GitHub Release.

## Extending OpenFactory

### Add a repository connector

Connector plugins are Python modules dropped into `<state>/openfactory_plugins/` (or the path in
`OPENFACTORY_PLUGIN_PATH`); they are imported at backend startup and register themselves with
`register_repo_provider`. Copy the pattern from an existing provider in
`src/backend/openfactory/connectors/`, then select yours with `OPENFACTORY_REPO_CONNECTOR`. See
[`docs/architecture.md`](docs/architecture.md#11-extension-points).

### Add an AI account type

Write an adapter in `src/backend/openfactory/harnesses/`; see
[`docs/ai-accounts.md`](docs/ai-accounts.md#add-an-account-type). Keep names of programs, providers,
and models inside `harnesses/` and `presets.py`.

### Add agents or skills

Agents and skills are **factory-owned**: they are constants in
`src/backend/openfactory/agents/skills.py`, shown read-only in the cockpit. A new role joins the
relay's contracts (view, conversation, message tools) and is a change to the factory. See
[`docs/agents.md`](docs/agents.md).

### Larger changes

Write or update an ADR in [`docs/adr/`](docs/adr/) for architecture-affecting decisions, and update
the relevant docs. Keep the cockpit as the **only** user entry point: new questions, graph
decisions, and review steps must surface there as interrupts.

## Conventions

- **Python** — extremely strict `ruff` (`select = ["ALL"]`, line length 100); unused imports,
  variables, arguments, and dead code are errors. Type hints and `async`/`await` throughout the
  backend.
- **Go** — stdlib only in `src/cli/`, apart from the linter; `gofmt` clean, `go vet` plus
  `go tool staticcheck` with all its checks (including unused declarations).
- **TypeScript** — strict mode with `noUnusedLocals`/`noUnusedParameters`, plus extremely strict
  `eslint` (`@eslint/js` recommended, `typescript-eslint` strictTypeChecked, React Hooks rules);
  unused code is an error.
- **Security boundaries** — the sandbox is untrusted. Keep mounts workspace-only (each
  role mounts exactly its own session directory), never hand a sandbox a GitHub token,
  and never read, log, or copy the login in an account's volume. Keep the role
  views intact: the implementer must never see a declared test path, the tester never a
  source path, and gate reports reach the implementer only through the sanitizer. See
  [`docs/architecture.md#7-security-model`](docs/architecture.md#7-security-model).
- **Generated/runtime files** — do not commit the state directory; it contains the generated
  manifest, secrets, Compose stack, plugins, and databases, and is gitignored.

## Pull request workflow

1. Branch from `main`.
2. Keep commits small and focused; write clear messages (Conventional Commits drive release bumps).
3. Run the [suite](docs/testing.md#running-the-suite).
4. Update docs and add an ADR when behavior or architecture changes.
5. Open a pull request describing the change and how you verified it; link related issues.

CI runs the test suite and publishes releases from `main`; the same checks run locally.

## Reporting issues and security

- For bugs, include steps to reproduce, expected vs. actual behavior, and the relevant
  versions/configuration.
- For security-sensitive reports, contact the maintainers privately instead of filing a public
  issue.

## License

OpenFactory is MIT-licensed. By contributing, you agree that your contributions are provided under
the same license.
