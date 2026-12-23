# Models and connectors

OpenFactory does not hardcode a model provider. Each agent asks for its own-name
alias — `factory/implementer`, `factory/planner`, `factory/orchestrator`,
`factory/tester`, `factory/reviewer`; a **model connector** decides what those aliases
point at. This mirrors repository connectors: the connector is the
source, the alias is the stable handle.

## Upstream vs downstream

Direction is relative to the gateway proxy:

```
OpenCode (sandbox)  ──request──▶  backend proxy  ──request──▶  model provider
    downstream                      (in-process)                upstream
```

- **Downstream** — toward the consumer. OpenCode and the sandbox are downstream of the proxy.
- **Upstream** — toward the source. The provider/model that actually generates tokens is upstream.
- An **upstream model** is therefore the real model behind a stable alias.

Because the alias is stable, we can swap providers or models and scope
credentials **without touching agent prompts or OpenCode config**.

In a pipeline sense "upstream" can also mean an earlier stage of processing. Here it
always refers to the provider side unless stated otherwise.

## Request path

```
agent (factory/implementer | factory/planner | factory/orchestrator | factory/tester | factory/reviewer)
  → OpenCode custom provider "factory" (OpenAI-compatible, baseURL = the backend's gateway)
  → gateway alias ("implementer" | "planner" | "orchestrator" | "tester" | "reviewer")
  → upstream model (e.g. OpenCode Console "claude-opus-5"; the planner and
    orchestrator ride a cheap-but-effective haiku/mini-class model such as
    "claude-haiku-5-5")
```

Only the backend holds the upstream API key. The sandbox sees a backend URL and a
short-lived gateway token (`OPENFACTORY_LLM_KEY`) scoped to every agent alias plus
the runtime-switching `switch/*` namespace, issued and revoked per agent session.
The proxy validates the token, rewrites the alias to the concrete model, attaches the
real credential (and the connector's session header), and streams the answer back.
The planner's interviews and issue drafting, and the orchestrator's routing and
brief relay, do not need the implementer's model — cheaper ones keep both
workflows frugal without touching prompts.

## Connectors

| Connector | Upstream | Key | Aliases |
| --- | --- | --- | --- |
| `opencode-zen` (default) | OpenCode Console pay-as-you-go, `https://opencode.ai/inference/openai/v1` | required | `implementer`, `planner`, `orchestrator`, `tester`, `reviewer` |
| `opencode-go` | OpenCode Go, `https://opencode.ai/inference/go/openai/v1` (adds `x-opencode-session`) | required | `implementer`, `planner`, `orchestrator`, `tester`, `reviewer` |
| `openai-compatible` | any OpenAI-compatible endpoint (vLLM, OpenRouter, Ollama, internal gateway) | optional | `implementer`, `planner`, `orchestrator`, `tester`, `reviewer` |

The cockpit's setup page is the primary way to choose: switching a connector applies that
preset's endpoint and default models (`opencode-go` → the Go endpoint with `glm-5.3`; its
planner preset stays on a Go-side model, since Go does not serve the Claude family)
and persists the choice in the database, `.openfactory/.env`, and the manifest. The
proxy resolves the preset from the live settings, so the switch applies immediately —
no service restart. Each preset's per-model billability is checked by the picker's
live preflight — the provider's own message names the model and what it is billed from.

For a manual or scripted install, the same preset is configured with:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-zen
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/inference/openai/v1
OPENFACTORY_ZEN_IMPLEMENTER_MODEL=claude-opus-5
OPENFACTORY_ZEN_PLANNER_MODEL=claude-haiku-5-5
OPENFACTORY_ZEN_ORCHESTRATOR_MODEL=claude-haiku-5-5
OPENFACTORY_ZEN_TESTER_MODEL=claude-opus-5
OPENFACTORY_ZEN_REVIEWER_MODEL=claude-opus-5
OPENCODE_API_KEY=...
```

For OpenCode Go, use the Go endpoint and Go model IDs with the same key:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=opencode-go
OPENFACTORY_ZEN_BASE_URL=https://opencode.ai/inference/go/openai/v1
OPENFACTORY_ZEN_IMPLEMENTER_MODEL=kimi-k3
# the planner and orchestrator follow the cheap default; the tester and
# reviewer follow the implementer default, each separately switchable per agent
OPENCODE_API_KEY=...
```

or:

```dotenv
OPENFACTORY_MODEL_CONNECTOR=openai-compatible
OPENFACTORY_OPENAI_BASE_URL=http://my-gateway/v1
OPENFACTORY_OPENAI_IMPLEMENTER_MODEL=my-model
OPENFACTORY_OPENAI_PLANNER_MODEL=my-cheap-planner
# optional: the orchestrator rides the cheap default; the tester and
# reviewer follow the implementer default unless each is set
OPENFACTORY_OPENAI_ORCHESTRATOR_MODEL=my-cheap-planner
OPENFACTORY_OPENAI_TESTER_MODEL=my-model
OPENFACTORY_OPENAI_REVIEWER_MODEL=my-model
OPENFACTORY_OPENAI_API_KEY=...
```

Then start the stack:

```bash
make up                           # seeds .openfactory/ and starts the Compose stack
```

`openfactory up` seeds the generated `.env` and the manifest on first run. The
preset is recorded in `.openfactory/openfactory.yaml`; when the cockpit
switches connectors, it persists the preset and the backend's proxy picks it
up from the live settings on the next request. Changing the agent runtime
credential in the cockpit updates the `.env` and the in-memory settings the
same way — no service restart is involved.

### OpenCode notes

- OpenCode's OpenAI-compatible surfaces are sufficient for the gateway proxy.
  Console serves chat completions under `/openai/v1`; the proxy appends
  `/chat/completions` to the configured base.
- Model IDs evolve. The cockpit's picker merges the endpoint's live listing with OpenCode's
  published models catalog (`https://models.opencode.ai` — the same database `opencode models`
  pages through, matched by base URL), so new ids appear without a factory update. A manual or
  scripted install still checks `https://opencode.ai/inference/openai/v1/models` (Console) or
  `https://opencode.ai/inference/go/openai/v1/models` (Go) and updates
  `OPENFACTORY_ZEN_IMPLEMENTER_MODEL` itself.
- Keys are created in the [OpenCode Console](https://opencode.ai/console): sign in, add credits,
  then use the account menu (top right) → **Account → Personal API keys → Add API key**. Console
  personal keys look like `oc_sk_...`; older `sk-...` keys are not renewed by signing in again.
- Free models such as **Big Pickle** appear on the Console listing, not the Go listing. They work
  through the gateway only while the Console free allowance is available; once it is exhausted the
  endpoint returns `429 FreeUsageLimitError`, and a Go subscription does not add those models to the
  Go API catalog. What does not exist is keyless access: without a key, OpenCode refuses requests,
  which is why the keyless `opencode-free` connector was removed; legacy manifests are upgraded to
  `opencode-zen`.
- The only path without a model key is a local OpenAI-compatible endpoint (Ollama, vLLM) via the
  `openai-compatible` connector. The OpenCode API key and the GitHub token are mandatory
  everywhere else.
- In the cockpit, connecting the OpenCode agent runtime asks for the API key **before** the model
  preset: the hosted endpoints answer `/models` only for an authenticated request. The model
  picker offers that live listing **merged with OpenCode's published catalog**, so a listing that
  lags or hides ids (contributor, free-tier, freshly added models) never narrows the choice —
  `opencode models` and the picker page through the same database. The one-token **Check & use**
  preflight then decides whether a chosen model works with the key, with the provider's own
  message naming what failed; the bindings in force stay in the list even when both sources are
  unreachable.
- The model an agent runs on can be changed at any time in Settings; any id the connector offers —
  paid or free (for example `big-pickle`) — is accepted after the one-token check.
- OpenCode Go uses the same personal API key with the
  `https://opencode.ai/inference/go/openai/v1` endpoint and **requires** an `x-opencode-session`
  header on every chat request. The `opencode-go` connector adds it automatically; runtime
  connection and the model preflights send it during verification as well.

## Connection verification

`openfactory doctor` checks the real connection, and the cockpit's setup runs the same checks
when you connect a runtime or repository:

- **Model** — list `/models`, confirm the selected id is offered, then send one tiny
  `/chat/completions` request. 401/403 is a failure; 429 (free quota/rate limit) is a warning that
  still proves reachability.
- **Model switch** — the cockpit runs the same one-token request before saving a new agent model.
  A model the endpoint rejects (400 for an excluded model, 401/403 for a rejected key, 429 for an
  exhausted quota) or cannot reach is not saved; the provider's message is shown instead, so an
  unusable choice cannot fail at run time.
- **GitHub** — call `/user` when a token is present, read the repository, and check that the token
  can push. A token without push access cannot open or merge pull requests.
- **No key** — local OpenAI-compatible endpoints are verified without an API key. Hosted
  OpenCode connectors always require one; setup refuses to connect without it.

`openfactory status` prints the implementer's effective model (the operator's saved
choice for the implementer or the connector default) plus the connector that supplies
it; `openfactory doctor` checks the stack — Docker, the state directory, the generated
files, backend reachability, and pending decisions — without touching model bindings.
Per-agent bindings are proven where they are chosen: the cockpit's **Check & use**
preflight sends one tiny completion through the gateway before any model switch is
saved. The cockpit shows each agent's model in its agent settings.

## Adding a connector

Implement the `ModelConnector` protocol (`src/backend/openfactory/connectors/models.py`):
a `name`, a `description`, and optionally the preset fields
(`default_base_url`, `default_implementer_model`, `default_planner_model`) that the
cockpit applies when the connector is selected. The backend resolves every
request's upstream from the active settings, so a connector only needs to
describe its endpoint and defaults. Register
it with `register_model_connector`, or drop it into the plugins directory
(`<state>/openfactory_plugins/`, or the path in `OPENFACTORY_PLUGIN_PATH`) as a module that
registers itself at import time — copy the pattern from an existing connector.

The backend imports plugins from the plugin path at startup. Milestone 2 evolves this
into packaging/entry points.

## Failure handling

The proxy passes provider responses through unchanged, so the provider's own
error text (rate limits, auth, entitlement) reaches the agent's output
intact. The backend's send loop reacts: rate-limited sends are retried with
backoff, an auth-looking failure re-mints the session token once, and
anything else fails the run with the surfaced message. Per-run tokens isolate
spend and failures; if a token cannot be issued the run fails with that
error rather than falling back silently.
