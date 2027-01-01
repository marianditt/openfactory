# Testing

OpenFactory keeps a sharp line between the **production factory** and the **test factory**.

- Production code always uses sandboxed agents and the configured repository and
  issue-tracker connectors (GitHub by default). It never constructs a fake agent, a demo
  repository, or a simulated run.
- The test factory lives in `openfactory.testing`: a deterministic `FakeAgent` (the
  implementer), `FakePlannerAgent`, and the relay fakes — `FakeOrchestratorAgent`
  (whose default chain is TDD then completion: tester → implementer → commit, with
  the structured `CommitDecision`; never commit while a rebase conflict is
  unresolved), `FakeTesterAgent`, `FakeImplementationReviewerAgent` — plus a `FakeGate` for the
  checks stages, a `FixtureRepoProvider`, a `FakeIssueTracker`, and an explicit
  installer. The delegate fakes write their changes for real — the graph derives
  each round's changed files from the workspace — and their `rogue_files` parameter
  writes out-of-view paths so the view guards are exercised against actual file
  changes. They refuse to construct unless `Settings(testing=True)` is set.
- `OPENFACTORY_TESTING=1` is the only switch that enables the test factory. Production startup
  never registers the fixture provider or the fake tracker, and never imports the fake agents.

This separation keeps tests fast and deterministic without leaking demo behavior into the user
experience.

## Test tiers

The suite is organized by what a test proves; each feature owns its own module.

| Tier | What it proves | Where |
| --- | --- | --- |
| **Unit** | Pure helpers and parsers: setup/readiness, connection checks, the adapters' configuration and output parsing, manifest rendering, settings resolution, the languages and their commands, test results, the cockpit's diff parsing and formatting, and the run dossier's frames, memory, peers, and privacy rules. | `src/backend/tests/test_setup.py`, `test_harnesses.py`, `test_messages.py`, `test_tools.py`, `test_dossier.py`, `test_languages.py`, `test_test_results.py`, `test_config.py`, `test_manifest.py`, `src/frontend/src/lib/*.test.ts` |
| **Component** | One collaborator in isolation: SQLite store/queue, Docker sandbox command construction, the agent runner with both adapters and its fallbacks, AI accounts, the sign-in terminal, the host filter, the containerized gate, GitHub client auth/ref parsing, and the cockpit's setup, model lists, sign-in window, and interrupt panel. | `src/backend/tests/test_store.py`, `test_github.py`, `test_agent_runner.py`, `test_accounts.py`, `test_terminal.py`, `test_egress.py`, `test_checks.py`, `test_sandbox.py`, `src/agent-tools/*_test.go`, `src/frontend/src/components/*.test.tsx` |
| **Integration** | Collaborators wired together: GitHub provider against a local bare remote + mocked API, plugin registry loading, the full LangGraph with the fake relay — orchestrator, tester, implementation reviewer — the test gate, and the fixture repository — including the check-fix loop, the tester's out-of-glob guard, the implementation reviewer's rejection and orchestrator re-routing, rebase-conflict delegation, the human escalation interrupt, and cancellation (on node entry, mid-node, and over a pending question); the plan graph with the fake planner and fake issue tracker — the interview, the confirm decision, the revise loop, and filing; and the respond, retry, resume-verification, and diagnostics routes over a wired app. | `src/backend/tests/test_github.py`, `test_graph.py`, `test_plan.py`, `test_plugins.py`, `test_interrupts_api.py`, `test_runs_api.py`, `test_diagnostics_api.py` |
| **Acceptance** | User-visible flows: `openfactory up` seeds a valid state directory (manifest, `.env`, Compose stack); a repository and an AI account activate the factory; a used-up account pauses and continues a run; the committed stack honors the split-network and secret-handling contracts; a run reaches PR review and merge; `reset` removes generated state. | `src/cli/internal/...` Go tests, `src/backend/tests/test_setup.py`, `test_stack.py`, `test_blocked.py`, `test_pr_review.py`, `test_system.py` |
| **End-to-end** | A real process boundary: smoke run against a running backend, the split-network boundary check (agents reach their AI providers only, the gate reaches the internet), and live `doctor` connectivity checks. | `scripts/smoke_backend.py`, `scripts/verify_sandbox.sh`, `openfactory doctor` |

## Running the suite

```bash
uv sync --all-packages --all-extras
uv run ruff check src/backend && uv run pytest src/backend/tests

cd src/frontend     # the cockpit
pnpm install
pnpm exec eslint . && pnpm typecheck && pnpm test && pnpm build

cd src/cli          # the CLI; the same in src/agent-tools
go vet ./... && go tool staticcheck ./... && go test ./...
```

How the backend's tests are written, and which helper fits which test, is in
[`src/backend/tests/README.md`](../src/backend/tests/README.md). It lies beside the tests because the
tester agent sees nothing else of the repository.

The quality gate's tests run the real analyzers, so `lizard`, `jscpd`, and `opengrep` must be on the
`PATH`, at the versions that `docker/quality/Dockerfile` and `src/backend/analyzers` pin.
`.github/workflows/release.yml` shows how to install them.

The default suite needs no AI account, no GitHub token, and no Docker. It does include the tests
that exercise the Docker CLI — the backend's upgrade path and the CLI's no-sudo wipe and
gate-network idempotence — which skip honestly (rather than fake the daemon) on a host without it.
The cockpit's dev-only test toolchain (vitest, jsdom, Testing Library) installs with `pnpm install`;
the first `pnpm install` after a cockpit dependency change refreshes
`src/frontend/pnpm-lock.yaml`, so commit the refreshed lockfile alongside `package.json`. Tests that
need the test factory opt in explicitly:

```python
Settings(_env_file=None, testing=True, repo_connector="fixture", issue_tracker="fake")
```

Network-facing checks accept injected HTTP clients or are mocked, so the default run stays
offline. The only mandatory guard is that production modules never import `openfactory.testing`;
`test_production_agent_is_sandboxed` and `test_test_factory_requires_explicit_testing` (in
`src/backend/tests/test_testing_mode.py`) enforce it.

## End-to-end checks

```bash
# Terminal 1: explicit test factory
OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture \
  uv run uvicorn openfactory.api.app:app --reload --port 8000

# Terminal 2
uv run python scripts/smoke_backend.py
./scripts/verify_sandbox.sh
```

For a real connectivity check without starting the stack, connect an AI account or a repository in
the cockpit, or run `openfactory doctor` against your running services. The doctor reports whether the
backend answers and any pending decisions.
