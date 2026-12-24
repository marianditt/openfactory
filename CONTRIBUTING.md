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
The **test factory** (deterministic agent + fixture repository) needs no model key and no Docker
sandbox, so you can do most backend work with only Python and `uv`. It is opt-in and never part of
a production configuration.

## Repository layout

```
src/backend/       Python control plane
  openfactory/
    api/            FastAPI routes + SSE
    automation/     LangGraph graphs (implement relay, plan interview), runner, state
    agents/         per-role OpenCode agent runner, prompts, persistent-session runtime
    views.py        role-specific workspace projections built from the manifest
    layout.py       the apps: layout contract — parsing, validation, classification
    reports.py      gate reports reduced to the implementer's view (fail closed)
    checks.py       the static-checks gate: specs, discovery, containerized runner
    tokens.py       per-run gateway tokens (mint, scope, revoke)
    proxy.py        the in-process model-gateway proxy
    testing/        test-only fake relay + planner agents, fixture provider, installer
    connectors/     repo providers, issue trackers, model connectors, plugin loader
    opencode/       bundle injection (agents/skills/config/plugin), NDJSON parsing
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
  internal/assets/ the release Compose template, default gateway config, completions
src/frontend/      React + TypeScript cockpit (pnpm project)
  src/
    pages/          Runs, Run detail, Inbox, Settings
    components/     nav, composer, phase graph, log stream, diff, interrupts, PR card
    hooks/          TanStack Query + SSE
    lib/            API client, types, pipeline specs, formatting
docker/agent/         the minimal OpenCode agent sandbox image
docker/checks/        the checks (gate) toolchain sandbox image
fixtures/           Fixture repo used only by the test factory
docs/               Architecture, API, OpenCode integration, models, cockpit, ADRs
scripts/            Installer, demo, smoke test, sandbox verification
```

The root `openfactory.yaml` is the workspace layout manifest: its `apps:` registry declares
each app's source directory and test files — the backend (`src/backend`, tests
`src/backend/tests/**`), the CLI (`src/cli`, tests `src/cli/**/*_test.go`), and the
cockpit (`src/frontend`, tests `src/frontend/src/**/*.test.{ts,tsx}`) — the same contract
OpenFactory enforces on the repositories it runs (see `fixtures/demo-repo/openfactory.yaml`
for the schema).

## Set up a development environment

```bash
git clone https://github.com/marianditt/openfactory.git
cd openfactory
make install          # uv sync --all-packages --all-extras + pnpm install
make cli              # builds ./bin/openfactory from src/cli/
```

`make install` installs the backend workspace and cockpit dependencies; `make cli` builds the
lifecycle CLI. The cockpit's dev-only test toolchain (vitest, jsdom, Testing Library) installs the
same way; the first `pnpm install` after a cockpit dependency change refreshes
`src/frontend/pnpm-lock.yaml`, so commit the refreshed lockfile alongside `package.json` to keep image
and CI installs pinned. A local env file is optional for test-factory work; copy `.env.example` to
`.openfactory/.env` (or a root `.env` for quick overrides) when you need non-default settings.
Generated project state — manifest, secrets, Compose stack, gateway config, plugins, and data —
all lives under `.openfactory/` when you work in the checkout (dev mode); delete it with
`./bin/openfactory reset`. Check your setup with:

```bash
make doctor
```

## Run locally with hot reload

The production path needs a real model and repository configuration. For backend work without
either, run the explicit test factory:

```bash
# terminal 1: deterministic agent + fixture repository
OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture make dev-backend

# terminal 2
make dev-cockpit      # → http://localhost:5173
```

Dispatch a run and follow it from the terminal:

```bash
make demo
OPENFACTORY_DEMO_ANSWER="Yes, add a test" make demo   # answer the clarify interrupt automatically
```

Without `OPENFACTORY_TESTING=1`, `make dev-backend` runs the real OpenCode agent. You then need a
model key (a local endpoint can be keyless) and the sandbox images
(`make sandbox-images` — the minimal agent image and the gate's toolchain image).

## Tests and checks

See [`docs/testing.md`](docs/testing.md) for the production/test-factory split and the unit,
component, integration, acceptance, and end-to-end tiers.

Run these before opening a pull request:

```bash
make test             # pytest src/backend/tests + cockpit UI tests + go test ./... (src/cli)
make lint             # strict ruff + go vet/staticcheck + eslint + tsc --noEmit
cd src/frontend && pnpm build   # production build
```

End-to-end and sandbox checks (need a running stack/Docker):

```bash
make smoke            # create → interrupt → answer → diff against a running backend
make sandbox-check    # verify the agent network blocks egress, the gate network allows it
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

### Add a model or repository connector

Connector plugins are Python modules dropped into `<state>/openfactory_plugins/` (or the path in
`OPENFACTORY_PLUGIN_PATH`); they are imported at backend startup and register themselves with
`register_model_connector` or `register_repo_provider`. Copy the pattern from an existing connector
in `src/backend/openfactory/connectors/models.py`, then select yours with
`OPENFACTORY_MODEL_CONNECTOR` / `OPENFACTORY_REPO_CONNECTOR`. See
[`docs/models.md`](docs/models.md) and
[`docs/architecture.md`](docs/architecture.md#11-extension-points).

### Add agents, skills, or tools

Agents and skills are **factory-owned**: the five role definitions and their skills are
constants in `src/backend/openfactory/opencode/bundle.py`, injected into every run
workspace and displayed read-only in the cockpit. Extending the roster means changing
the factory — a new role joins the relay's contracts (view, session, result protocol)
rather than dropping a file into a workspace. Each agent rides a stable gateway alias
(`factory/implementer`, `factory/planner`, `factory/orchestrator`, `factory/tester`,
`factory/reviewer`), so changing upstream models never touches prompts. The writing
roles also get the factory-injected `workspace_bulk_fs` tool: workspace-relative bulk
move/copy/delete/rename with glob/regex selectors, a per-role path policy, and
whole-batch validation that fails atomically — see
[`docs/opencode-integration.md`](docs/opencode-integration.md).

### Larger changes

Write or update an ADR in [`docs/adr/`](docs/adr/) for architecture-affecting decisions, and update
the relevant docs. Keep the cockpit as the **only** user entry point: new questions, graph
decisions, and review steps must surface there as interrupts.

## Conventions

- **Python** — extremely strict `ruff` (`select = ["ALL"]`, line length 100); unused imports,
  variables, arguments, and dead code are errors. Type hints and `async`/`await` throughout the
  backend. Run `make lint`.
- **Go** — stdlib only in `src/cli/`; `gofmt` clean, `go vet` plus pinned `staticcheck -checks=all`
  (including unused declarations) are part of `make lint`.
- **TypeScript** — strict mode with `noUnusedLocals`/`noUnusedParameters`, plus extremely strict
  `eslint` (`@eslint/js` recommended, `typescript-eslint` strictTypeChecked, React Hooks rules);
  unused code is an error. Run `make lint`.
- **Security boundaries** — the sandbox is untrusted. Keep mounts workspace-only (each
  role mounts exactly its own session directory), pass secrets only through the backend,
  and never hand the sandbox a GitHub token or the provider credential. Keep the role
  views intact: the implementer must never see a declared test path, the tester never a
  source path, and gate reports reach the implementer only through the sanitizer. See
  [`docs/architecture.md#7-security-model`](docs/architecture.md#7-security-model).
- **Generated/runtime files** — do not commit the state directory; it contains the generated
  manifest, secrets, Compose stack, gateway config, plugins, and databases, and is gitignored.

## Pull request workflow

1. Branch from `main`.
2. Keep commits small and focused; write clear messages (Conventional Commits drive release bumps).
3. Run `make test` and `make lint` (plus `pnpm build` for cockpit changes).
4. Update docs and add an ADR when behavior or architecture changes.
5. Open a pull request describing the change and how you verified it; link related issues.

CI runs the test suite and publishes releases from `main`; the same checks run locally through
`make test` and `make lint`.

## Reporting issues and security

- For bugs, include steps to reproduce, expected vs. actual behavior, and the relevant
  versions/configuration.
- For security-sensitive reports, contact the maintainers privately instead of filing a public
  issue.

## License

OpenFactory is MIT-licensed. By contributing, you agree that your contributions are provided under
the same license.
