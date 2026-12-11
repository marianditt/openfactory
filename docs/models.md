# Models and connectors

OpenFactory does not hardcode a model provider. Agents ask for stable aliases
(`factory/coder`, `factory/planner`); a **model connector** decides what those
aliases point at. This mirrors repository connectors: the connector is the
source, the alias is the stable handle.

## Upstream vs downstream

Direction is relative to the gateway:

```
OpenCode (sandbox)  ──request──▶  LiteLLM  ──request──▶  model provider
   downstream                    proxy                     upstream
```

- **Downstream** — toward the consumer. OpenCode and the backend are downstream of the gateway.
- **Upstream** — toward the source. The provider/model that actually generates tokens is upstream.
- An **upstream model** is therefore the real model behind a LiteLLM alias.

Because the alias is stable, we can swap providers or models, add retries/fallbacks, and
scope keys **without touching agent prompts or OpenCode config**.

In a pipeline sense "upstream" can also mean an earlier stage (planner before coder). Here it
always refers to the provider side unless stated otherwise.

## Request path

```
agent (factory/coder)
  → OpenCode custom provider "factory" (OpenAI-compatible, baseURL = LiteLLM)
  → LiteLLM alias "coder"
  → upstream model (e.g. OpenCode Zen "gpt-5.3-codex")
```

Only LiteLLM holds the upstream API key. The sandbox sees a LiteLLM URL and a short-lived virtual
key (`OPENFACTORY_LLM_KEY`) scoped to `coder`/`planner`, issued and revoked per agent invocation.

## Connectors

| Connector | Upstream | Aliases |
| --- | --- | --- |
| `opencode-zen` (default) | OpenCode Console, `https://opencode.ai/zen/v1` | `coder`, `planner` |
| `opencode-go` | OpenCode Go, `https://opencode.ai/inference/go/v1` | `coder`, `planner` |
| `openai-compatible` | any OpenAI-compatible endpoint (vLLM, OpenRouter, Ollama, internal gateway) | `coder`, `planner` |

Configure with:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-zen
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/zen/v1
OPENFACTORY_ZEN_CODER_MODEL=gpt-5.3-codex
OPENFACTORY_ZEN_PLANNER_MODEL=claude-haiku-4-5
OPENCODE_API_KEY=...
```

For OpenCode Go, use the Go endpoint and Go model IDs with the same key:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-go
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/inference/go/v1
OPENFACTORY_ZEN_CODER_MODEL=kimi-k3
OPENFACTORY_ZEN_PLANNER_MODEL=glm-5.3-flash
OPENCODE_API_KEY=...
```

or:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=openai-compatible
OPENFACTORY_OPENAI_BASE_URL=http://my-gateway/v1
OPENFACTORY_OPENAI_CODER_MODEL=my-coder
OPENFACTORY_OPENAI_PLANNER_MODEL=my-planner
OPENFACTORY_OPENAI_API_KEY=...
```

Then render the gateway config and start the stack:

```bash
make models                       # writes docker/litellm/config.yaml
docker compose up --build
```

`make models` is also a dependency of `make up`. With guided setup, `openfactory init` records the
choice in `openfactory.yaml`, and `openfactory up` re-renders the gateway from it.

### OpenCode notes

- OpenCode's OpenAI-compatible surfaces are sufficient for LiteLLM.
- Model IDs evolve. Check `https://opencode.ai/zen/v1/models` (Console) or the Go model list, then
  update `OPENFACTORY_ZEN_CODER_MODEL` / `OPENFACTORY_ZEN_PLANNER_MODEL` and re-render.
- Keys are created in the [OpenCode Console](https://opencode.ai/console): sign in, add credits,
  then use the account menu (top right) → **Account → Personal API keys → Add API key**.
- Free models such as Big Pickle only run inside the OpenCode client; they are not usable through
  an API key. Use the built-in demo agent, a local OpenAI-compatible endpoint, or a paid
  Console/Go key for OpenFactory runs.
- OpenCode Go uses the same personal API key with the
  `https://opencode.ai/inference/go/v1` endpoint. The `opencode-go` connector sets that endpoint
  and Go model defaults.

## Adding a connector

Implement the `ModelConnector` protocol (`backend/src/openfactory/connectors/models.py`):
a `name`, a `description`, and `litellm_config(settings)` returning a LiteLLM mapping. Register
it with `register_model_connector`, or scaffold a local plugin with:

```bash
openfactory add connector model my-gateway
```

The backend imports plugins from the manifest's plugin path at startup. Milestone 2 evolves this
into packaging/entry points.

## Failure handling

LiteLLM owns retries and fallbacks. The backend observes failures through the sandbox exit
code, the agent's emitted result, and proxy health. Per-invocation virtual keys isolate spend and
failures; if a key cannot be issued the run fails with the gateway error rather than falling back
silently.
