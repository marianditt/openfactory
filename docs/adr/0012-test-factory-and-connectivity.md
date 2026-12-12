# ADR 0012 — Separate the test factory and verify real connections

- Status: Accepted
- Date: 2026-12-12

## Context

Milestone 0 shipped a deterministic fake agent and a fixture repository as convenient defaults.
They made the first run work without a model key or Docker, but they also leaked into production
paths: the API reported a fake-agent flag, the cockpit rendered "deterministic agent" labels, the
database could contain demo runs, and guided setup could configure a project that never contacted a
real model or repository. A first-run experience that silently uses fakes is misleading.

At the same time, local development and the test suite still need a fast, offline path through the
same graph, store, and API.

## Decision

- The fake agent, fixture repository, and test-mode installer live in the `openfactory.testing`
  package. They refuse to construct unless `Settings(testing=True)` is set.
- Production always resolves `get_agent_runner()` to the sandboxed `OpenCodeAgent`, and the
  production repo registry contains only real providers (GitHub plus the local-directory base for
  plugins). Non-test runs require a real repository.
- `OPENFACTORY_TESTING=1` is the explicit opt-in used by tests and local acceptance runs. The
  backend lifespan registers the fixture provider only in that branch. Production modules never
  import `openfactory.testing`.
- Guided setup configures only production values: a real OpenCode or OpenAI-compatible model and,
  optionally, a real GitHub repository. It never offers demo agents or fixture repositories.
- Guided setup and `openfactory doctor` verify connectivity rather than just validating shape:
  model listing plus one small completion, and GitHub auth plus repository push permission. A
  failed check never aborts automatically; the user can change the value, retry, or continue with
  an explicitly unverified configuration.
- A model key is optional. `opencode-free` sends no key to the Zen endpoint; an exhausted free
  quota is reported as a warning because reachability is proven. Local OpenAI-compatible endpoints
  may also be keyless.
  **Update (2026-12-12):** keyless access does not exist — without an API key, OpenCode refuses
  gateway requests with the free-limit message, so the keyless `opencode-free` connector cannot
  back production runs and has been removed; legacy manifests upgrade to `opencode-zen`. Free
  models such as Big Pickle remain ordinary models on the Console/Go listings and work through the
  gateway with a key. The OpenCode API key and the GitHub token are now mandatory, model choices
  are listed from the endpoint (paged, no free-typed ids), and the Console/Go base URLs were
  corrected to `/inference/openai/v1` and `/inference/go/openai/v1` (Go requires an
  `x-opencode-session` header, added automatically).
- `status`, `doctor`, `/api/health`, `/api/config`, and the cockpit report the concrete model the
  agent will run, plus the connector that supplies it. "fake agent" flags are gone.

## Consequences

- The default test suite and local development need no model key, GitHub token, or Docker, but must
  opt in explicitly; there is no accidental fake production path.
- The test factory covers unit, component, integration, acceptance, and end-to-end tiers against the
  same production graph and API. See [`../testing.md`](../testing.md).
- First-run users see honest failures and actionable setup guidance instead of a demo that appears
  to work.
- Free models can be rate-limited; setup reports that limitation and points at the paid options
  instead of pretending the free tier is unaffected.
