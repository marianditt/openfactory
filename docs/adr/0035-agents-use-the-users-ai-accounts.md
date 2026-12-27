# ADR 0035 — Agents use the user's AI accounts through each provider's own program

- Status: Accepted
- Date: 2026-12-27
- Supersedes: ADR 0005 (model connectors), ADR 0016 (runtime model switching), and the virtual
  keys of ADR 0011
- Amends: ADR 0014, ADR 0015, and ADR 0018

## Context

All model traffic went through a gateway in the backend. It held a provider API key and gave each
run a temporary token. This tied the factory to one program and to API keys. A Claude
subscription can only be used through Anthropic's own program with its own login. Routing such a
login through a gateway, or collecting it, is not permitted. The same is true in spirit for the
other subscriptions people want to use.

## Decision

**Each provider's program runs unmodified and signs in by itself.** The gateway, its tokens, the
model connectors, and custom OpenAI-compatible endpoints are removed.

- One adapter per program (`harnesses/`) translates the shared contract: access rules, command
  line, output, sign-in. The rest of the code, the skills, and the dossier name no program,
  provider, or model. `presets.py` is the one exception and holds the default models.
- A sign-in is the program's own, in a terminal inside the cockpit. The backend passes the bytes
  through and neither logs nor stores them. It accepts the connection only from its own page.
- The login lives in a Docker volume per account. OpenFactory never reads it.
- Agent containers reach the internet only through a filter in the backend that tunnels TLS to a
  fixed list of hosts.
- Claude Code may not be redistributed. OpenFactory ships a build recipe, and the user's machine
  downloads the pinned version.
- The sandbox images follow the backend's release. The first install used to write their names
  into `.env`, which kept every later release on the first sandbox.

## Consequences

**The isolation of credentials is weaker than before.** An agent container used to hold a token
that was worthless elsewhere. Now the program inside it holds the real login. These controls
remain: the agents' file tools cannot open the account's directory or `/proc`, there is no shell,
the container has no other tools, and only the providers' hosts are reachable. A flaw in the
program itself could expose the login. The user can revoke it with the provider at any time.

Users of earlier versions have to sign in once. Their model choices are kept.

A new program needs an adapter and nothing else.

## Alternatives considered

- **Keep the gateway for API keys and add accounts beside it.** Two ways to reach a model, two
  security models, and twice the setup for users.
- **Read or copy the login into a gateway.** Not permitted by the provider, and OpenFactory would
  hold credentials it has no need for.
