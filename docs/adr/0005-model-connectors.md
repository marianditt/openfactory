# ADR 0005 — Models are supplied by connectors, fronted by LiteLLM

- Status: Accepted
- Date: 2026-12-10

## Context

Agents need a model, but we do not want provider choices baked into prompts, OpenCode config, or the
backend. Users may bring an OpenCode Zen key, a vLLM/OpenRouter endpoint, or an internal gateway.
We also want one place for retries, fallbacks, spend limits, and key isolation. "Upstream" (the
provider side) and "downstream" (the consumer side) must be unambiguous.

## Decision

- Introduce a **model connector**: the source of models, mirroring repo connectors. M0 ships
  `opencode-zen` (default) and `openai-compatible`.
- Agents/OpenCode always request stable aliases `factory/coder` and `factory/planner`.
  **Update (2026-12-12):** the planner agent was removed — one implementer agent implements the task
  directly, so the single stable alias is `factory/coder`.
- A connector renders a LiteLLM `model_list` (`openfactory models render`), mapping aliases
  (`coder`, `planner`) to upstream models. **Update (2026-12-12):** `model_list` maps only `coder`.
- All model traffic flows through **LiteLLM**. Only the proxy holds upstream keys. In M0 the sandbox
  gets the LiteLLM master key as `OPENFACTORY_LLM_KEY`; M1 replaces it with per-job virtual keys.
- Direction is defined relative to the gateway: upstream = provider, downstream = consumer.

## Consequences

- Swapping providers/models is configuration plus a re-render, not a code change.
- One stable request path: agent → LiteLLM → upstream.
- A new provider is a small `ModelConnector` implementation; M2 makes this a manifest/entry-point
  package with a scaffold command.
- Zen model ids drift, so they are env-configurable and re-rendered.
- M0's shared master key is not isolation; it is a local single-user shortcut.
