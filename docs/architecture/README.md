# Architecture

The structure follows [arc42](https://arc42.org/overview), reduced to what matters now.

## Context

The Product Owner uses the cockpit in a browser. The factory works on a copy of the product from
GitHub, calls Claude Code or OpenCode, and publishes pull requests.

## Building blocks

| Part | Responsibility |
|---|---|
| [Flow](../../apps/factory/flow.ts) | Decides the next step from the recorded steps. Pure and bounded |
| [Engine](../../apps/factory/engine.ts) | Carries out decisions, one run at a time, with time limits |
| [Store](../../apps/factory/store.ts) | Keeps runs and steps in SQLite |
| [Workshop](../../apps/factory/workshop.ts) | Does the work of each step |
| [Crew](../../apps/factory/crew.ts) | Knows the models and how to start both agent programs |
| [Sandbox](../../apps/factory/sandbox.ts) | Runs commands in disposable containers |
| [Repository](../../apps/factory/repository.ts) | Keeps a run's copy of the product and publishes it |
| [Commands](../../apps/factory/commands.ts) | Start, stop, upgrade and remove the factory as a [service](../../apps/factory/service.ts) |
| [Server](../../apps/factory/server.ts) | Serves the [cockpit](../../apps/factory/web/app.js) and its API |
| [Phone entrance](../../apps/factory/phone.ts) | Opens the server to the Tailscale network |

## Addresses

One process serves everything on port 4100: the cockpit at `/` and its API below `/api/`.

| Address | Who can connect |
|---|---|
| `127.0.0.1:4100` | Programs on the same machine |
| The machine's Tailscale address, port 4100 | Devices in the Tailscale network |

## A run

Plan → build → check → review → publish. A rejection leads back to build, a broken step is repeated,
and a question waits for the Product Owner. The state is never stored apart from the steps, so a
restart continues where the record ends.

## Agents

An agent gets its instructions from the factory's [templates](../../apps/factory/prompts/rules.md),
never from the product. It sees the product's files, its instructions and one folder for its answer.
Only the builder can change the product's files.

## Safety

- Containers have no privileges. Checks also have no network.
- Git's own directory stays outside the agents' reach.
- The GitHub account stays on the host.
- Agents cannot use the factory: both addresses refuse their containers.

**Known gaps**

- An agent can read the sign-in of its own agent program.
- Agents have unrestricted network access ([issue](../../product/epics/factory-builds-itself/limited-network.md)).
- Nobody writes acceptance tests independently yet.

## Decisions

- [ADR 1: TypeScript without runtime dependencies](decisions/0001-typescript-without-dependencies.md)
- [ADR 2: The recorded steps are the state](decisions/0002-steps-are-the-state.md)
- [ADR 3: Every merge is a release, and its commits give the version](decisions/0003-release-every-merge.md)
