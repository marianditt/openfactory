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
  → upstream model (e.g. OpenCode Console "claude-opus-5")
```

Only LiteLLM holds the upstream API key. The sandbox sees a LiteLLM URL and a short-lived virtual
key (`OPENFACTORY_LLM_KEY`) scoped to `coder`/`planner`, issued and revoked per agent invocation.

## Connectors

| Connector | Upstream | Key | Aliases |
| --- | --- | --- | --- |
| `opencode-zen` (default) | OpenCode Console pay-as-you-go, `https://opencode.ai/inference/openai/v1` | required | `coder`, `planner` |
| `opencode-go` | OpenCode Go, `https://opencode.ai/inference/go/openai/v1` (adds `x-opencode-session`) | required | `coder`, `planner` |
| `opencode-free` | OpenCode free models, `https://opencode.ai/zen/v1` — served to the OpenCode app only, not usable through the gateway | not required | `coder`, `planner` |
| `openai-compatible` | any OpenAI-compatible endpoint (vLLM, OpenRouter, Ollama, internal gateway) | optional | `coder`, `planner` |

Configure with:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-zen
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/inference/openai/v1
OPENFACTORY_ZEN_CODER_MODEL=claude-opus-5
OPENFACTORY_ZEN_PLANNER_MODEL=claude-haiku-5-5
OPENCODE_API_KEY=...
```

For OpenCode Go, use the Go endpoint and Go model IDs with the same key:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-go
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/inference/go/openai/v1
OPENFACTORY_ZEN_CODER_MODEL=kimi-k3
OPENFACTORY_ZEN_PLANNER_MODEL=glm-5.3-flash
OPENCODE_API_KEY=...
```

For OpenCode's free models (no key is sent, but these are served to the OpenCode app only and
will be refused through the gateway):

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-free
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/zen/v1
OPENFACTORY_ZEN_CODER_MODEL=big-pickle
OPENFACTORY_ZEN_PLANNER_MODEL=deepseek-v4.1-flash-free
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
make models                       # writes .openfactory/docker/litellm/config.yaml
make up                           # renders, then starts the Compose stack
```

`make models` is also a dependency of `make up`. With guided setup, `openfactory init` records the
choice in `.openfactory/openfactory.yaml`, and `openfactory up` re-renders the gateway from it.

### OpenCode notes

- OpenCode's OpenAI-compatible surfaces are sufficient for LiteLLM. Console serves chat
  completions under `/openai/v1`; LiteLLM appends `/chat/completions` to the configured base.
- Model IDs evolve. Check `https://opencode.ai/inference/openai/v1/models` (Console) or
  `https://opencode.ai/inference/go/v1/models` (Go), then update
  `OPENFACTORY_ZEN_CODER_MODEL` / `OPENFACTORY_ZEN_PLANNER_MODEL` and re-render.
- Keys are created in the [OpenCode Console](https://opencode.ai/console): sign in, add credits,
  then use the account menu (top right) → **Account → Personal API keys → Add API key**. Console
  personal keys look like `oc_sk_...`; older `sk-...` keys are not renewed by signing in again.
- OpenCode only serves **free-tier chat models to its own app**. Other clients — LiteLLM included —
  are refused with the free-limit message even when they hold a Console key, so `opencode-free`
  cannot back production runs through the gateway. The connector remains for reachability checks;
  failed runs surface the upstream `429 Free usage limit reached` message unchanged.
- The genuinely keyless option is a local OpenAI-compatible endpoint (Ollama, vLLM) via the
  `openai-compatible` connector.
- OpenCode Go uses the same personal API key with the
  `https://opencode.ai/inference/go/openai/v1` endpoint and **requires** an `x-opencode-session`
  header on every chat request. The `opencode-go` connector adds it automatically; the guided
  setup and `openfactory doctor` send it during verification as well.

## Connection verification

`openfactory init` and `openfactory doctor` check the real connection, not just the shape of the
configuration:

- **Model** — list `/models`, confirm the selected id is offered, then send one tiny
  `/chat/completions` request. 401/403 is a failure; 429 (free quota/rate limit) is a warning that
  still proves reachability.
- **GitHub** — call `/user` when a token is present, read the repository, and check that the token
  can push. A token without push access cannot open or merge pull requests.
- **No key** — keyless free models and local OpenAI-compatible endpoints are verified without an
  API key.

`openfactory status` and `openfactory doctor` always print the concrete model behind the stable
`factory/coder` alias, plus the connector that supplies it. The cockpit shows the same model in the
top bar and Settings page.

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
