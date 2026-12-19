# ADR 0016 — Runtime model switching per agent

- Status: Accepted
- Date: 2026-12-13

## Context

An agent's model was fixed by the environment (`OPENFACTORY_ZEN_CODER_MODEL`, rendered into the
static LiteLLM config at `up`). Switching meant editing configuration and restarting the
gateway. The operator wanted the opposite: pick a model for an agent **in the settings, while
the factory runs**, persisted so the next run uses it.

Two constraints shaped the design: the gateway's `model_list` is a static rendered file, and
the backend only ever reads env + database (never the manifest) at runtime.

## Decision

- **The database is the source of the current choice.** A new `agent_settings` table holds one
  row per agent (`agent`, `model`, `updated_at`); the cockpit's model picker writes it through
  `PUT /api/agents/{name}/model`, and the agent resolves it before every send. No restart, no
  re-render.
- **The gateway gains a `switch/*` wildcard entry** (rendered next to the stable `coder` alias
  by every connector): a request for `switch/<model>` forwards `<model>` to the connector's
  upstream unchanged. Verified against a real LiteLLM with a real key database: wildcard
  routing substitutes the model id, and virtual keys accept a `["coder", "switch/*"]` scope —
  including when the restriction is concrete (`switch/kimi-k3`).
- **The OpenCode alias stays `factory/coder`.** Only its binding moves: the per-run
  `opencode.json` sets the alias's `modelID` to `switch/<model>` when the database has a
  choice for the agent, else `coder`. Nothing in prompts, skills, or agent definitions
  changes.
- **Session keys are scoped to `["coder", "switch/*"]`**, so whatever the operator picks stays
  reachable under the per-instance key (ADR 0011's scoping principle is preserved).
- **The catalog comes from the connector live**: `GET <base>/models`, served best-effort at
  `GET /api/agents`. **Update (2026-12-19):** a provider's live listing can be a subset of what
  OpenCode itself serves — `opencode models` pages through OpenCode's published models database,
  which carries ids the endpoint listing hides. The catalog is therefore the union of the live
  listing and that published catalog, matched by base URL, and the picker always adds the
  bindings in force. The preflight, never the listing, decides whether a choice works with the
  operator's key. When both sources are unreachable, the picker still offers the current and
  default bindings rather than blocking the operator.

## Consequences

- A model switch costs one database write and applies from the next run (in practice, the next
  send — mid-run switches take effect for the next round).
- The gateway config must be re-rendered once (`openfactory up`) to carry the `switch/*`
  entry; afterwards, switching never touches it again.
- `GET /api/health` reports the implementer's *effective* model (database choice or default).
- Future agents (reviewer, planner) get the same mechanism for free: one `agent_settings`
  row and one provider alias each.
