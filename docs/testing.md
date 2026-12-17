# Testing

OpenFactory keeps a sharp line between the **production factory** and the **test factory**.

- Production code always uses the sandboxed OpenCode agent and the configured repository and
  issue-tracker connectors (GitHub by default). It never constructs a fake agent, a demo
  repository, or a simulated run.
- The test factory lives in `openfactory.testing`: a deterministic `FakeAgent` and
  `FakePlannerAgent`, a `FakeGate` for the checks stages, a `FixtureRepoProvider`, a
  `FakeIssueTracker`, and an explicit installer. These refuse to
  construct unless `Settings(testing=True)` is set.
- `OPENFACTORY_TESTING=1` is the only switch that enables the test factory. Production startup
  never registers the fixture provider or the fake tracker, and never imports the fake agents.

This separation keeps tests fast and deterministic without leaking demo behavior into the user
experience.

## Test tiers

The suite is organized by what a test proves, even when a few tests live in the same file today.

| Tier | What it proves | Where |
| --- | --- | --- |
| **Unit** | Pure helpers and parsers: setup/readiness, connection checks, OpenCode event parsing, manifest rendering, connector config, checks discovery/resolution. | `backend/tests/test_setup.py`, `test_opencode.py`, `test_checks.py`, `test_m1.py` |
| **Component** | One collaborator in isolation: SQLite store/queue, virtual-key gateway, Docker sandbox command construction, the persistent-session runtime (`open`/`send`/`close`), the containerized gate, GitHub client auth/ref parsing. | `backend/tests/test_store.py`, `test_github.py`, `test_opencode.py`, `test_checks.py`, `test_m1.py` |
| **Integration** | Collaborators wired together: GitHub provider against a local bare remote + mocked API, plugin registry loading, the full LangGraph with the test agent, test gate, and fixture repository — including the check-fix loop, the human escalation interrupt, and cancellation (on node entry, mid-node, and over a pending question); the plan graph with the fake planner and fake issue tracker — the interview, the confirm decision, the revise loop, and filing. | `backend/tests/test_github.py`, `test_graph.py`, `test_plan.py`, `test_m1.py` |
| **Acceptance** | User-visible flows: `openfactory up` seeds a valid state directory (manifest, `.env`, gateway config, Compose stack); the cockpit connects a repository and runtime to activate the factory; `reset` removes generated state; a run reaches PR review and merge. | `cli/internal/...` Go tests, `backend/tests/test_setup.py`, `test_m1.py`, `test_system.py` |
| **End-to-end** | A real process boundary: smoke run against a running backend, the split-network boundary check (agent network internal, gate network egress-enabled), and live `doctor` connectivity checks. | `scripts/smoke_backend.py`, `scripts/verify_sandbox.sh`, `openfactory doctor` |

## Running the suite

```bash
make test             # backend pytest suite
make lint             # ruff + cockpit typecheck
cd cockpit && pnpm build
```

The default suite needs no model key, no GitHub token, and no Docker. Tests that need the test
factory opt in explicitly:

```python
Settings(_env_file=None, testing=True, repo_connector="fixture", issue_tracker="fake")
```

Network-facing checks accept injected HTTP clients or are mocked, so the default run stays
offline. The only mandatory guard is that production modules never import `openfactory.testing`;
`test_production_agent_is_opencode` and `test_test_factory_requires_explicit_testing` enforce it.

## End-to-end checks

```bash
# Terminal 1: explicit test factory
OPENFACTORY_TESTING=1 OPENFACTORY_REPO_CONNECTOR=fixture make dev-backend

# Terminal 2
make smoke
make sandbox-check
```

For a real connectivity check without starting the stack, connect the runtime or repository in the
cockpit, or run `make doctor` against your running services. The doctor reports the reachable
backend and gateway and any pending decisions.
